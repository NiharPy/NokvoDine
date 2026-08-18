#!/usr/bin/env python3
"""Measure what each few-shot group is actually worth, so pruning is evidence-led.

    .venv/bin/python -m tests.eval.benchmark.ablate [--sample 250] [--min-group 2]

The prompt reached 6.5K tokens and 52 few-shots by accretion — each round added
examples for whatever the previous round got wrong, and nothing ever measured
whether the older ones were still carrying weight. Deciding by eye which to cut
would just be a different guess.

Method
------
Few-shots are grouped by the intent they teach (derived from the few-shot's own
`primary_intent`, never a hand-maintained list). Each group is removed, the
sample is re-scored, and the delta against baseline is the group's marginal
value. A group whose removal costs nothing is dead weight.

Runs on a **stratified sample of the dev split only**. Two reasons: the holdout
must not influence prompt content even indirectly, and a full 1,500-case run per
group would take hours. The sample is drawn with a fixed seed so every group is
scored against identical cases.

Cost note: this makes roughly `groups x sample` classifier calls. Default
settings are about 3,000 calls, ~25 minutes at concurrency 4.

Reads the prompt; writes nothing. Prune decisions stay a human edit to `llm.py`,
informed by this table.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.router.classifiers import llm as llm_module  # noqa: E402
from app.router.classifiers.llm import LLMClassifier  # noqa: E402
from app.router.normalize import detect_language  # noqa: E402

HERE = Path(__file__).parent
DATASET = HERE / "dataset.jsonl"
BASELINE = "<baseline: all few-shots>"


def _dev_sample(size: int, seed: int = 20260817) -> list[dict]:
    """Stratified by expected intent, so a small sample still covers the taxonomy."""
    rows = [
        json.loads(line)
        for line in DATASET.read_text().splitlines()
        if line.strip()
    ]
    dev = [r for r in rows if r["split"] == "dev"]
    by_intent: dict[str, list[dict]] = collections.defaultdict(list)
    for row in dev:
        by_intent[row["expected_intent"]].append(row)

    rng = random.Random(seed)
    for bucket in by_intent.values():
        rng.shuffle(bucket)

    # Round-robin across intents until the sample is full: proportional sampling
    # would leave the rare intents — which are where the errors live — unmeasured.
    picked: list[dict] = []
    order = sorted(by_intent)
    index = 0
    while len(picked) < size and any(by_intent.values()):
        bucket = by_intent[order[index % len(order)]]
        if bucket:
            picked.append(bucket.pop())
        index += 1
    return picked


def _groups() -> dict[str, list[int]]:
    """Few-shot indices keyed by the intent each one teaches."""
    out: dict[str, list[int]] = collections.defaultdict(list)
    for i, (_, answer) in enumerate(llm_module.FEWSHOT):
        out[json.loads(answer)["primary_intent"]].append(i)
    return dict(out)


async def _score(cases: list[dict], concurrency: int) -> float:
    classifier = LLMClassifier()
    sem = asyncio.Semaphore(concurrency)

    async def one(case: dict) -> bool:
        async with sem:
            for attempt in range(4):
                try:
                    result = await classifier.classify(
                        case["message"], detect_language(case["message"])
                    )
                except Exception:  # noqa: BLE001 — a 429 is not a wrong answer
                    await asyncio.sleep(2**attempt * 2)
                    continue
                return bool(result) and result.intent.value == case["expected_intent"]
            return False

    hits = await asyncio.gather(*[one(c) for c in cases])
    return sum(hits) / len(hits)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=250)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--min-group",
        type=int,
        default=2,
        help="only ablate groups with at least this many few-shots; "
        "singletons are additionally tested together as one batch",
    )
    args = parser.parse_args()

    cases = _dev_sample(args.sample)
    groups = _groups()
    original = list(llm_module.FEWSHOT)

    big = {k: v for k, v in groups.items() if len(v) >= args.min_group}
    singletons = [i for k, v in groups.items() if len(v) < args.min_group for i in v]

    print(f"{len(original)} few-shots in {len(groups)} intent groups")
    print(f"ablating {len(big)} groups with >={args.min_group} examples, "
          f"plus all {len(singletons)} singletons as one batch")
    print(f"sample: {len(cases)} stratified dev cases, "
          f"{len(set(c['expected_intent'] for c in cases))} intents covered\n")

    trials: list[tuple[str, list[int]]] = [(BASELINE, [])]
    trials += sorted(big.items(), key=lambda kv: -len(kv[1]))
    if singletons:
        trials.append((f"<all {len(singletons)} singleton groups>", singletons))

    started = time.perf_counter()
    results: list[tuple[str, int, float]] = []
    baseline = None
    for label, drop in trials:
        keep = [s for i, s in enumerate(original) if i not in set(drop)]
        llm_module.FEWSHOT = keep
        try:
            score = await _score(cases, args.concurrency)
        finally:
            llm_module.FEWSHOT = original
        if baseline is None:
            baseline = score
        delta = (score - baseline) * 100
        results.append((label, len(drop), delta))
        mins = (time.perf_counter() - started) / 60
        print(f"  [{mins:5.1f}m] {label:<44} n={len(drop):<3} "
              f"{score:6.1%}  {delta:+6.1f}pp")

    # The noise floor is NOT binomial sampling error. gpt-5.4-nano rejects
    # `temperature`, so the classifier runs at default sampling and is genuinely
    # non-deterministic: measured over 3 identical runs of 100 dev cases, 19% of
    # cases changed label and accuracy ranged 85.0-88.0%, a 3.0pp spread.
    #
    # Treating that 3.0pp as the per-100-case floor and scaling as 1/sqrt(n)
    # gives the band below. Any single delta inside it is indistinguishable from
    # re-running the same prompt twice, so it can never justify a prune on its
    # own — which is exactly the mistake the earlier binomial estimate invited.
    noise = 3.0 * (100 / len(cases)) ** 0.5

    print(f"\n=== VERDICT (baseline {baseline:.1%}) ===")
    print(f"  Measured noise floor at n={len(cases)}: +/-{noise:.1f}pp "
          "(model non-determinism, not sampling error).")
    print("  A delta inside that band means the ablation could not measure the")
    print("  group's value here — NOT that the group is worthless.")
    print(f"\n  {'group':<44} {'examples':>8} {'delta':>8}")
    for label, count, delta in sorted(results[1:], key=lambda r: -r[2]):
        if delta < -noise:
            verdict = "KEEP — carries weight"
        elif delta > noise:
            verdict = "PRUNE — removal helped"
        else:
            verdict = "inconclusive (within noise)"
        print(f"  {label:<44} {count:>8} {delta:>+7.1f}pp  {verdict}")

    inconclusive = sum(1 for _, _, d in results[1:] if abs(d) <= noise)
    if inconclusive:
        print(f"\n  {inconclusive} of {len(results) - 1} groups landed inside the "
              "noise band. To resolve those, either raise --sample so the floor "
              f"drops (n=1000 gives +/-{3.0 * (100 / 1000) ** 0.5:.1f}pp) or "
              "repeat each trial and average.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
