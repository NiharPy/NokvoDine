#!/usr/bin/env python3
"""Run all 1,500 cases through the ACTUAL router and record raw results.

    .venv/bin/python -m tests.eval.benchmark.run_benchmark [--limit N] [--concurrency N]

Uses `IntentRouter` from `app.router.service` — the same object `/api/chat`
uses. No routing logic is reimplemented here, and nothing in `app/` is modified.

Scoring lives in `analyze.py`. This script only collects. Keeping collection and
scoring separate means the expensive run happens once and can be re-scored under
different config without re-hitting Azure.

Quota note: the classifier's LLM tier shares phi-4-mini's 20K TPM, and its
prompt is ~1.3k tokens, so sustained concurrency will 429. Default concurrency
is deliberately low and 429s are retried with backoff rather than counted as
router failures — a 429 is a harness/quota artefact, not a routing mistake.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.router.config import get_config  # noqa: E402
from app.router.service import IntentRouter  # noqa: E402

DATASET = Path(__file__).with_name("dataset.jsonl")
RESULTS = Path(__file__).with_name("results.jsonl")


@dataclass
class Record:
    id: str
    message: str
    ok: bool
    error: str | None
    predicted_intent: str | None
    predicted_complexity: str | None
    confidence: float | None
    model: str | None
    capability_rank: int | None
    source: str | None
    detected_language: str | None
    predicted_intents: list[str] | None
    constraint_count: int | None
    escalated: bool | None
    escalation_reason: str | None
    latency_ms: float | None
    attempts: int


async def run_one(
    router: IntentRouter, case: dict, cfg, sem: asyncio.Semaphore
) -> Record:
    async with sem:
        attempts = 0
        last_error = None
        # A 429 means the shared quota is saturated, not that routing failed.
        # Retry with backoff so quota pressure never masquerades as accuracy loss.
        for attempt in range(4):
            attempts = attempt + 1
            try:
                decision = await router.route(case["message"])

                # The router degrades internally rather than raising, so a
                # quota failure arrives as source="failure", not an exception.
                # Retrying on the exception alone never fired (attempts>1 == 0
                # across 1500 cases) and quota exhaustion was silently recorded
                # as an `unknown` prediction.
                if decision.source == "failure" and attempt < 3:
                    await asyncio.sleep(2 ** attempt * 3)
                    continue

                mapped = cfg.model_for_intent(decision.intent)
                return Record(
                    id=case["id"],
                    message=case["message"],
                    ok=True,
                    error=None,
                    predicted_intent=decision.intent.value,
                    predicted_complexity=decision.complexity.value,
                    confidence=decision.confidence,
                    model=decision.model,
                    capability_rank=cfg.capability_of(decision.model),
                    source=decision.source,
                    detected_language=decision.language,
                    predicted_intents=[i.value for i in decision.intents],
                    constraint_count=decision.constraint_count,
                    # Escalated = the served model differs from the intent's
                    # own tier model. Derived from config, never hardcoded.
                    escalated=decision.model != mapped,
                    escalation_reason=decision.escalation_reason,
                    latency_ms=decision.latency_ms,
                    attempts=attempts,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                if "429" in str(exc) or "rate" in str(exc).lower():
                    await asyncio.sleep(2 ** attempt * 2)
                    continue
                break

        return Record(
            id=case["id"], message=case["message"], ok=False, error=last_error,
            predicted_intent=None, predicted_complexity=None, confidence=None,
            model=None, capability_rank=None, source=None,
            detected_language=None, predicted_intents=None,
            constraint_count=None, escalated=None, escalation_reason=None,
            latency_ms=None, attempts=attempts,
        )


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="run only the first N")
    parser.add_argument("--concurrency", type=int, default=6)
    args = parser.parse_args()

    cases = [
        json.loads(line)
        for line in DATASET.read_text().splitlines()
        if line.strip()
    ]
    if args.limit:
        cases = cases[: args.limit]

    cfg = get_config()
    # One router for the whole run, matching production: the embedding index is
    # resolved once rather than per request.
    router = IntentRouter(config=cfg)
    sem = asyncio.Semaphore(args.concurrency)

    print(f"Running {len(cases)} cases through the live router "
          f"(concurrency={args.concurrency})…")
    print(f"  capability ladder: "
          f"{[cfg.model_at_capability(i) for i in range(len(cfg.models))]}")

    started = time.perf_counter()
    done = 0
    records: list[Record] = []

    tasks = [asyncio.create_task(run_one(router, c, cfg, sem)) for c in cases]
    for coro in asyncio.as_completed(tasks):
        records.append(await coro)
        done += 1
        if done % 100 == 0 or done == len(cases):
            rate = done / max(time.perf_counter() - started, 1e-6)
            failed = sum(1 for r in records if not r.ok)
            print(f"    {done}/{len(cases)}  {rate:.1f}/s  errors={failed}")

    by_id = {r.id: r for r in records}
    ordered = [by_id[c["id"]] for c in cases if c["id"] in by_id]

    RESULTS.write_text(
        "\n".join(json.dumps(asdict(r), ensure_ascii=False) for r in ordered) + "\n"
    )

    elapsed = time.perf_counter() - started
    failed = [r for r in ordered if not r.ok]
    print(f"\n  wrote {len(ordered)} records to {RESULTS.name} in {elapsed:.0f}s")
    if failed:
        print(f"  {len(failed)} case(s) errored (excluded from accuracy, reported):")
        for r in failed[:5]:
            print(f"    {r.id} {r.error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
