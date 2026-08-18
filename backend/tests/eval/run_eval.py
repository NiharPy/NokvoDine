#!/usr/bin/env python3
"""Live accuracy harness. Hits real Azure endpoints — costs money, needs keys.

Separate from the offline suite on purpose. `pytest` must stay fast, free and
deterministic so it can gate every commit; measuring whether a *model* labels
Telugu correctly is a different question, answered on demand.

    export AZURE_AI_ENDPOINT=https://nokvoprod.cognitiveservices.azure.com/
    export AZURE_AI_API_KEY=...
    .venv/bin/python tests/eval/run_eval.py

    --tier embedding   skip the LLM tier, to measure kNN alone
    --verbose          print every case, not just the misses

Reports accuracy overall, per language and per complexity tier, plus which
tier answered. Watch the tier mix: if the LLM tier is answering most traffic,
the exemplar set needs work — that is the cost regression to catch early.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.router.config import get_config  # noqa: E402
from app.router.classifiers.embedding import EmbeddingClassifier  # noqa: E402
from app.router.classifiers.fastpath import FastPathClassifier  # noqa: E402
from app.router.classifiers.llm import LLMClassifier  # noqa: E402
from app.router.exemplars import all_exemplars  # noqa: E402
from app.router.normalize import normalize  # noqa: E402
from app.router.service import IntentRouter  # noqa: E402

GOLDEN = Path(__file__).with_name("golden_set.jsonl")


def load_cases() -> list[dict]:
    return [
        json.loads(line)
        for line in GOLDEN.read_text().splitlines()
        if line.strip()
    ]


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", choices=["all", "embedding"], default="all")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if not os.environ.get("AZURE_AI_ENDPOINT") or not os.environ.get("AZURE_AI_API_KEY"):
        print("AZURE_AI_ENDPOINT and AZURE_AI_API_KEY must be set.", file=sys.stderr)
        return 2

    cases = load_cases()
    router = IntentRouter(
        config=get_config(),
        fastpath=FastPathClassifier(),
        embedding=EmbeddingClassifier(),
        llm=None if args.tier == "embedding" else LLMClassifier(),
    )

    intent_hits = 0
    model_hits = 0
    by_lang: dict[str, list[int]] = defaultdict(list)
    by_tier: dict[str, list[int]] = defaultdict(list)
    by_seen: dict[str, list[int]] = defaultdict(list)
    sources: Counter[str] = Counter()
    group_rows: list[tuple[dict, bool]] = []
    latencies: list[float] = []
    misses: list[tuple[dict, object]] = []

    # Which golden cases are verbatim exemplars. Scoring those alongside novel
    # phrasings inflates the headline — the router is being asked to recall a
    # string it was handed, not to generalise. Reported separately so the
    # honest number ("unseen") is always visible.
    seen_keys = {normalize(t) for t, _ in all_exemplars()}

    print(f"Evaluating {len(cases)} cases (tier={args.tier})…\n")

    for case in cases:
        decision = await router.route(case["text"])

        intent_ok = decision.intent.value == case["intent"]
        # Model correctness is what actually matters: two intents in the same
        # tier route identically, and confusing them costs nothing.
        model_ok = decision.model == case["model"]

        intent_hits += intent_ok
        model_hits += model_ok
        by_lang[case.get("lang", "?")].append(model_ok)
        by_tier[_tier_of(case["model"])].append(model_ok)
        by_seen["seen" if normalize(case["text"]) in seen_keys else "unseen"].append(
            model_ok
        )
        sources[decision.source] += 1
        group_rows.append((case, bool(model_ok)))
        if decision.latency_ms:
            latencies.append(decision.latency_ms)

        if not model_ok:
            misses.append((case, decision))
        if args.verbose:
            mark = "ok " if model_ok else "MISS"
            print(
                f"  [{mark}] {case['text'][:58]:60} "
                f"{decision.intent.value:38} {decision.model:14} "
                f"conf={decision.confidence:.2f} via={decision.source}"
            )

    total = len(cases)
    print(f"\n{'=' * 68}")
    print(f"  model accuracy   {model_hits}/{total}  ({model_hits / total:.1%})")
    print(f"  intent accuracy  {intent_hits}/{total}  ({intent_hits / total:.1%})")
    if latencies:
        ordered = sorted(latencies)
        print(
            f"  latency          p50 {ordered[len(ordered) // 2]:.0f}ms  "
            f"p95 {ordered[int(len(ordered) * 0.95)]:.0f}ms"
        )

    print("\n  seen vs unseen  (seen = verbatim exemplar; unseen is the real signal)")
    for kind in ("unseen", "seen"):
        results = by_seen.get(kind, [])
        if results:
            print(
                f"    {kind:8} {sum(results)}/{len(results)}  "
                f"({sum(results) / len(results):.0%})"
            )

    print("\n  by language")
    for lang, results in sorted(by_lang.items()):
        print(f"    {lang:8} {sum(results)}/{len(results)}  ({sum(results) / len(results):.0%})")

    print("\n  critical groups (target >98%)")
    for label, pred in (("cart", lambda i: "cart" in i), ("price", lambda i: "price" in i)):
        hits = [
            ok for (case, ok) in group_rows if pred(case["intent"])
        ]
        if hits:
            print(f"    {label:8} {sum(hits)}/{len(hits)}  ({sum(hits)/len(hits):.0%})")
    indic = [ok for (case, ok) in group_rows if case.get("lang") in ("hi","te","hi-en","te-en")]
    if indic:
        print(f"    {'indic':8} {sum(indic)}/{len(indic)}  ({sum(indic)/len(indic):.0%})")

    print("\n  by tier")
    for tier, results in sorted(by_tier.items()):
        print(f"    {tier:8} {sum(results)}/{len(results)}  ({sum(results) / len(results):.0%})")

    print("\n  answered by")
    for source, n in sources.most_common():
        print(f"    {source:10} {n:3}  ({n / total:.0%})")

    if misses:
        print(f"\n  {len(misses)} miss(es):")
        for case, decision in misses:
            print(f"    {case['text'][:64]}")
            print(
                f"      expected {case['intent']} → {case['model']}\n"
                f"      got      {decision.intent.value} → {decision.model} "
                f"(conf {decision.confidence:.2f}, via {decision.source})"
            )

    # Non-zero exit on regression, so this can gate a release if wanted.
    return 0 if model_hits / total >= 0.85 else 1


def _tier_of(model: str) -> str:
    """Resolved from config, so renaming or reassigning models can't stale it."""
    for tier, name in get_config().tiers.items():
        if name == model:
            return tier.value
    return "?"


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
