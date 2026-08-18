#!/usr/bin/env python3
"""Diff two benchmark runs over the identical 1,500 cases.

    .venv/bin/python -m tests.eval.benchmark.compare results_v4_phase12.jsonl results.jsonl

`analyze.py` scores one run. This answers the different question a change
actually raises: what did it fix, and what did it break? A headline number that
moves up can still hide a regression in a specific intent, and the v4 round did
exactly that — cart accuracy rose 16.7 points while multi-intent fell 12.5.

Reads only; writes nothing. Scoring rules are `analyze.py`'s, restated here
rather than imported so a change to the report format cannot silently change
what "correct" means in a comparison.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.router.config import get_config  # noqa: E402
from app.router.taxonomy import INTENT_COMPLEXITY, Intent  # noqa: E402

from .analyze import CRITICAL_GROUPS  # noqa: E402

HERE = Path(__file__).parent
DATASET = HERE / "dataset.jsonl"

# Intents that CHANGE STATE when acted on. Sourced from the router's own
# `high_risk_intents` so the safety metric and the embedding cache's refusal
# list cannot silently diverge — if one is edited the other follows.
#
# `item_price` and `item_availability` are removed here: they are high-risk to
# answer from a stale cache (that is why config lists them) but answering one
# wrongly does not mutate a cart or an order, which is what this metric counts.
_HIGH_RISK = set(
    get_config().classifier.get("embedding_cache", {}).get("high_risk_intents", [])
)
TRANSACTIONAL = (_HIGH_RISK - {"item_price", "item_availability"}) | {
    "reorder_request",
    "simple_confirmation",
}

# What a diner acts on directly: state changes plus the three facts they decide
# from. Matches `analyze.py`'s critical set, plus order_status.
CRITICAL_INTENTS = _HIGH_RISK | {"order_status", "reorder_request"}


def _rows(results: Path) -> dict[str, dict]:
    dataset = {
        json.loads(line)["id"]: json.loads(line)
        for line in DATASET.read_text().splitlines()
        if line.strip()
    }
    out = {}
    for line in results.read_text().splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        case = dataset.get(record["id"])
        if case is None:
            continue
        out[record["id"]] = {**case, **record}
    return out


def _tier(intent: str) -> str:
    return INTENT_COMPLEXITY[Intent(intent)].value


def _correct(row: dict) -> bool:
    return bool(row.get("ok")) and row.get("predicted_intent") == row["expected_intent"]


def _routing_equivalent(row: dict) -> bool:
    """Right model served it, even if the label was wrong.

    Reported separately and never folded into the headline: it is a cost/latency
    measure, not an understanding measure.
    """
    if not row.get("ok") or not row.get("predicted_intent"):
        return False
    return _tier(row["predicted_intent"]) == _tier(row["expected_intent"])


def _slice_report(name: str, before: list[dict], after: list[dict]) -> str:
    b = sum(map(_correct, before)) / len(before) if before else 0.0
    a = sum(map(_correct, after)) / len(after) if after else 0.0
    delta = (a - b) * 100
    arrow = "  " if abs(delta) < 0.05 else ("UP" if delta > 0 else "DOWN")
    return f"  {name:<34} {b:6.1%} -> {a:6.1%}  {delta:+6.1f}pp  {arrow}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()

    before = _rows(HERE / args.before)
    after = _rows(HERE / args.after)
    shared = sorted(set(before) & set(after))
    if not shared:
        print("no overlapping case ids — are these runs of the same dataset?")
        return 1

    b = [before[i] for i in shared]
    a = [after[i] for i in shared]
    print(f"{args.before}  ->  {args.after}     ({len(shared)} shared cases)\n")

    print("=== HEADLINE ===")
    print(_slice_report("Overall label accuracy", b, a))
    unseen = [i for i in shared if not before[i]["exemplar_overlap"]]
    print(
        _slice_report(
            "UNSEEN (primary metric)",
            [before[i] for i in unseen],
            [after[i] for i in unseen],
        )
    )
    holdout = [i for i in shared if before[i]["split"] == "holdout"]
    print(
        _slice_report(
            "Holdout 20%",
            [before[i] for i in holdout],
            [after[i] for i in holdout],
        )
    )

    rb = sum(map(_routing_equivalent, b)) / len(b)
    ra = sum(map(_routing_equivalent, a)) / len(a)
    print(
        f"  {'Routing-equivalent (separate)':<34} {rb:6.1%} -> {ra:6.1%}  "
        f"{(ra - rb) * 100:+6.1f}pp"
    )

    fb = sum(1 for r in b if r.get("source") == "failure") / len(b)
    fa = sum(1 for r in a if r.get("source") == "failure") / len(a)
    print(f"  {'Classifier failure rate':<34} {fb:6.1%} -> {fa:6.1%}")

    print("\n=== BY COMPLEXITY TIER ===")
    for tier in ("simple", "normal", "complex"):
        ids = [i for i in shared if _tier(before[i]["expected_intent"]) == tier]
        print(
            _slice_report(
                f"{tier} (n={len(ids)})",
                [before[i] for i in ids],
                [after[i] for i in ids],
            )
        )

    print("\n=== BY LANGUAGE ===")
    langs = collections.Counter(before[i]["language"] for i in shared)
    for lang, n in langs.most_common():
        ids = [i for i in shared if before[i]["language"] == lang]
        print(
            _slice_report(
                f"{lang} (n={n})",
                [before[i] for i in ids],
                [after[i] for i in ids],
            )
        )

    print("\n=== `unknown` AS A DECISION ===")
    print("  (failures excluded — a quota outage is not a rejection)")
    for label, rows in (("before", b), ("after", a)):
        real = [r for r in rows if r.get("source") != "failure"]
        predicted = [r for r in real if r.get("predicted_intent") == "unknown"]
        actual = [r for r in real if r["expected_intent"] == "unknown"]
        hits = [r for r in predicted if r["expected_intent"] == "unknown"]
        precision = len(hits) / len(predicted) if predicted else 0.0
        recall = len(hits) / len(actual) if actual else 0.0
        print(
            f"  {label:<8} precision {precision:6.1%} ({len(hits)}/{len(predicted)})"
            f"   recall {recall:6.1%} ({len(hits)}/{len(actual)})"
        )

    print("\n=== SEMANTIC SLICES ===")
    for label, predicate in CRITICAL_GROUPS.items():
        ids = [i for i in shared if predicate(before[i]["expected_intent"])]
        if ids:
            print(
                _slice_report(
                    f"{label} (n={len(ids)})",
                    [before[i] for i in ids],
                    [after[i] for i in ids],
                )
            )

    crit = [i for i in shared if before[i]["expected_intent"] in CRITICAL_INTENTS]
    print(
        _slice_report(
            f"CRITICAL INTENTS (n={len(crit)})",
            [before[i] for i in crit],
            [after[i] for i in crit],
        )
    )

    print("\n=== TRANSACTIONAL SAFETY ===")
    print("  A transactional message is one that should CHANGE STATE. Reading one")
    print("  as a question means the cart never moves; reading a question as one")
    print("  means it moves when it should not. Both are worse than a same-tier")
    print("  label mix-up, and neither is visible in the headline number.")
    for label, rows in (("v_before", b), ("v_after", a)):
        txn = [r for r in rows if r["expected_intent"] in TRANSACTIONAL]
        missed = [
            r
            for r in txn
            if r.get("predicted_intent")
            and r["predicted_intent"] not in TRANSACTIONAL
        ]
        nontxn = [r for r in rows if r["expected_intent"] not in TRANSACTIONAL]
        spurious = [
            r for r in nontxn if r.get("predicted_intent") in TRANSACTIONAL
        ]
        print(
            f"  {label:<9} missed mutation {len(missed):3}/{len(txn)} "
            f"({len(missed) / len(txn):5.1%})   "
            f"spurious mutation {len(spurious):3}/{len(nontxn)} "
            f"({len(spurious) / len(nontxn):5.1%})"
        )

    print("\n=== LATENCY (ms, end-to-end router decision) ===")
    for label, rows in (("v_before", b), ("v_after", a)):
        lat = sorted(r["latency_ms"] for r in rows if r.get("latency_ms"))
        if lat:
            p50 = lat[len(lat) // 2]
            p95 = lat[int(len(lat) * 0.95)]
            print(f"  {label:<9} p50 {p50:8.0f}   p95 {p95:8.0f}   n={len(lat)}")

    print("\n=== FIXED vs BROKEN (per intent, biggest movers) ===")
    moves: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for i in shared:
        was, now = _correct(before[i]), _correct(after[i])
        if was == now:
            continue
        moves[before[i]["expected_intent"]][0 if now else 1] += 1
    ranked = sorted(moves.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    print(f"  {'intent':<40} {'fixed':>6} {'broken':>7}  net")
    for intent, (fixed, broken) in ranked[:20]:
        net = fixed - broken
        print(f"  {intent:<40} {fixed:>6} {broken:>7}  {net:+d}")

    total_fixed = sum(v[0] for v in moves.values())
    total_broken = sum(v[1] for v in moves.values())
    print(f"\n  {'TOTAL':<40} {total_fixed:>6} {total_broken:>7}  "
          f"{total_fixed - total_broken:+d}")

    print("\n=== REGRESSIONS INTRODUCED (was right, now wrong) ===")
    regressed = [i for i in shared if _correct(before[i]) and not _correct(after[i])]
    for i in regressed[:25]:
        print(
            f"  {before[i]['expected_intent']:<34} -> "
            f"{after[i].get('predicted_intent')!s:<34} {after[i]['message'][:44]!r}"
        )
    if len(regressed) > 25:
        print(f"  ... and {len(regressed) - 25} more")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
