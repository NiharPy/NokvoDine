#!/usr/bin/env python3
"""Score the benchmark and produce the reports.

    .venv/bin/python -m tests.eval.benchmark.analyze

Reads `dataset.jsonl` (ground truth) + `results.jsonl` (router output). Writes
`report.md` and `results_full.json`.

The expected MODEL is derived from live config at scoring time, never read from
the dataset. That is what keeps the benchmark valid after a model reassignment:
ground truth fixes the *intent*, config decides which model that implies.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.router.config import get_config  # noqa: E402
from app.router.taxonomy import INTENT_COMPLEXITY, Intent  # noqa: E402

HERE = Path(__file__).parent
DATASET, RESULTS = HERE / "dataset.jsonl", HERE / "results.jsonl"
REPORT, FULL = HERE / "report.md", HERE / "results_full.json"

TARGETS = {
    "overall_intent": 0.97,
    "unseen_intent": 0.95,
    "cart": 0.98,
    "price": 0.98,
    "indic": 0.95,
    "unknown": 0.95,
}

CRITICAL_GROUPS = {
    "cart": lambda i: "cart" in i,
    "price": lambda i: i == "item_price",
    "availability": lambda i: i == "item_availability",
    "hours": lambda i: i == "restaurant_hours",
    "recommendations": lambda i: "recommendation" in i,
    "order_status": lambda i: i == "order_status",
    "cancellation": lambda i: "cancellation" in i,
    "previous_order": lambda i: "previous_order" in i or i == "reorder_request",
    "multi_intent": lambda i: i == "ambiguous_multi_intent_request",
}
INDIC = {"hi", "te", "hi-en", "te-en", "mx"}


def _load() -> list[dict]:
    truth = {
        json.loads(l)["id"]: json.loads(l)
        for l in DATASET.read_text().splitlines() if l.strip()
    }
    rows = []
    for line in RESULTS.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        t = truth.get(r["id"])
        if t:
            rows.append({**t, **{f"pred_{k}": v for k, v in r.items()}})
    return rows


def _failure_reason(row: dict, cfg) -> str:
    """Categorise a miss. Heuristic but explicit about which signal fired."""
    exp, got = row["expected_intent"], row["pred_predicted_intent"]
    conf = row["pred_confidence"] or 0.0
    lang, cat = row["language"], row["category"]
    words = len(row["message"].split())

    if got is None:
        return "classifier_failure"
    if exp == "unknown" and got != "unknown":
        return "unknown_handling"
    if got == "unknown" and exp != "unknown":
        return "over_unknown"
    if cat == "multi_intent":
        return "multi_intent_handling"
    if words <= 2:
        return "short_message_ambiguity"
    if lang == "mx":
        return "code_switching"
    if INTENT_COMPLEXITY[Intent(exp)] is INTENT_COMPLEXITY[Intent(got)]:
        # Same tier: routes identically, so this is a taxonomy/label boundary
        # issue rather than a routing error with cost consequences.
        return "same_tier_confusion"
    if lang in ("hi", "te"):
        return "language_comprehension"
    if lang in ("hi-en", "te-en"):
        return "transliteration"
    if conf < cfg.thresholds.low:
        return "confidence_calibration"
    if cat == "unknown":
        return "contextual_dependency"
    return "other"


def _rate(rows: list[dict], key) -> tuple[int, int]:
    hits = sum(1 for r in rows if key(r))
    return hits, len(rows)


def _pct(hits: int, total: int) -> str:
    return f"{hits / total:5.1%}" if total else "  n/a"


def main() -> int:
    cfg = get_config()
    rows = _load()
    if not rows:
        print("no results — run run_benchmark first", file=sys.stderr)
        return 2

    ladder = [cfg.model_at_capability(i) for i in range(len(cfg.models))]

    # Expected model derived from CONFIG, not stored in the dataset.
    for r in rows:
        exp_intent = Intent(r["expected_intent"])
        r["expected_model"] = cfg.model_for_intent(exp_intent)
        r["expected_capability"] = cfg.capability_of(r["expected_model"])
        r["intent_ok"] = r["pred_predicted_intent"] == r["expected_intent"]
        r["model_ok"] = r["pred_model"] == r["expected_model"]
        r["complexity_ok"] = r["pred_predicted_complexity"] == r["expected_complexity"]
        # Never routed BELOW the capability the intent's tier implies.
        r["capability_ok"] = (
            r["pred_capability_rank"] is not None
            and r["pred_capability_rank"] >= r["expected_capability"]
        )
        r["failure_reason"] = None if r["intent_ok"] else _failure_reason(r, cfg)

    ok = lambda r: r["intent_ok"]  # noqa: E731
    unseen = [r for r in rows if not r["exemplar_overlap"]]
    holdout = [r for r in rows if r["split"] == "holdout"]
    holdout_unseen = [r for r in holdout if not r["exemplar_overlap"]]

    L: list[str] = []
    def w(line: str = "") -> None:
        L.append(line)
        print(line)

    w("ROUTING EVALUATION")
    w("==================")
    w()
    w(f"Total tests: {len(rows)}")
    w(f"Capability ladder: {' < '.join(ladder)}")
    w(f"Tiers: {', '.join(f'{t.value}={m}' for t, m in cfg.tiers.items())}")
    w()
    w(f"Overall intent accuracy : {_pct(*_rate(rows, ok))}  ({sum(map(ok, rows))}/{len(rows)})")
    w(f"UNSEEN intent accuracy  : {_pct(*_rate(unseen, ok))}  ({sum(map(ok, unseen))}/{len(unseen)})   <-- PRIMARY")
    w(f"Holdout (20%)           : {_pct(*_rate(holdout, ok))}  ({sum(map(ok, holdout))}/{len(holdout)})")
    w(f"Holdout AND unseen      : {_pct(*_rate(holdout_unseen, ok))}  ({sum(map(ok, holdout_unseen))}/{len(holdout_unseen)})")
    # Routing-equivalent: the predicted intent sits in the SAME tier as the
    # expected one, so it routes to the same model. Reported ALONGSIDE exact
    # intent accuracy, never instead of it — a cart_add/cart_update mix-up costs
    # nothing today but is still a taxonomy failure, and it will matter once the
    # tool engine behaves differently for the two.
    routing_equiv = [
        r for r in rows
        if r["pred_predicted_intent"] is not None
        and INTENT_COMPLEXITY[Intent(r["expected_intent"])]
        is INTENT_COMPLEXITY[Intent(r["pred_predicted_intent"])]
    ]
    crit_intents = {
        i for i in (Intent.simple_cart_add, Intent.simple_cart_remove,
                    Intent.simple_cart_update, Intent.item_price,
                    Intent.item_availability, Intent.simple_cancellation_request,
                    Intent.order_modification)
    }
    critical = [r for r in rows if Intent(r["expected_intent"]) in crit_intents]
    w(f"Routing-equivalent acc  : {_pct(len(routing_equiv), len(rows))}"
      "   (same tier -> same model; NOT a substitute for exact accuracy)")
    w(f"Critical-intent accuracy: {_pct(*_rate(critical, ok))}"
      "   (cart / price / availability / cancel / modify)")
    w(f"Capability floor honoured: {_pct(*_rate(rows, lambda r: r['capability_ok']))}"
      "   (never served below the intent's tier)")
    w(f"Exact tier-model match  : {_pct(*_rate(rows, lambda r: r['model_ok']))}"
      "   (escalation counts as a mismatch here — see note)")
    w(f"Complexity field correct: {_pct(*_rate(rows, lambda r: r['complexity_ok']))}")
    w()
    w("  NOTE (harness): 'exact tier-model match' is NOT an error rate. Any")
    w("  legitimate escalation moves the model off the intent's tier model, so")
    w("  this number falls as escalation rises. 'Capability floor honoured' is")
    w("  the metric that actually tests routing correctness.")

    # -------------------------------------------------- per language
    w()
    w("Languages (authored label):")
    by_lang = defaultdict(list)
    for r in rows:
        by_lang[r["language"]].append(r)
    for lang in sorted(by_lang):
        g = by_lang[lang]
        w(f"  {lang:6} {_pct(*_rate(g, ok))}  ({sum(map(ok, g))}/{len(g)})")
    indic = [r for r in rows if r["language"] in INDIC]
    w(f"  {'INDIC':6} {_pct(*_rate(indic, ok))}  ({sum(map(ok, indic))}/{len(indic)})")

    # -------------------------------------------------- per tier
    w()
    w("Tiers (expected complexity):")
    by_tier = defaultdict(list)
    for r in rows:
        by_tier[r["expected_complexity"]].append(r)
    for tier in ("simple", "normal", "complex"):
        g = by_tier.get(tier, [])
        if g:
            w(f"  {tier:8} {_pct(*_rate(g, ok))}  ({sum(map(ok, g))}/{len(g)})")
    unk = [r for r in rows if r["expected_intent"] == "unknown"]
    floor_model = cfg.resolve_floor(cfg.thresholds.below_low)
    unk_routed = [r for r in unk if r["pred_model"] == floor_model]
    w(f"  {'unknown':8} {_pct(*_rate(unk, ok))}  ({sum(map(ok, unk))}/{len(unk)})"
      "   <-- LABEL accuracy")
    w(f"  {'':8} {_pct(len(unk_routed), len(unk))}  ({len(unk_routed)}/{len(unk)})"
      f"   <-- ROUTED to floor ({floor_model}), which is the behaviour that matters")

    # Precision AND recall. Recall alone is trivially gamed by calling
    # everything unknown, which is exactly the regression the last run showed.
    # Only genuine model rejections. A `failure`-sourced row is `unknown`
    # because failure_decision() labels it so, which is a classifier outage,
    # not a rejection — conflating them made precision look like 9.3% when the
    # real problem was quota exhaustion.
    predicted_unknown = [
        r for r in rows
        if r["pred_predicted_intent"] == "unknown" and r["pred_source"] != "failure"
    ]
    true_positives = [r for r in predicted_unknown if r["expected_intent"] == "unknown"]
    precision = len(true_positives) / len(predicted_unknown) if predicted_unknown else 0.0
    recall = len(true_positives) / len(unk) if unk else 0.0
    w()
    failures = [r for r in rows if r["pred_source"] == "failure"]
    w()
    w(f"Classifier failure rate : {_pct(len(failures), len(rows))}  ({len(failures)})"
      "   <-- infra/quota, NOT accuracy; excluded from unknown precision")
    w()
    w("Unknown detection, model rejections only (target: precision >95%, recall >90%):")
    w(f"  precision {precision:6.1%}  ({len(true_positives)}/{len(predicted_unknown)} "
      "predicted-unknown were truly unknown)")
    w(f"  recall    {recall:6.1%}  ({len(true_positives)}/{len(unk)} true unknowns caught)")
    over = len(predicted_unknown) - len(true_positives)
    w(f"  over-unknown: {over} classifiable messages wrongly rejected")

    # -------------------------------------------------- critical groups
    w()
    w("Critical groups:")
    crit: dict[str, tuple[int, int]] = {}
    for label, pred in CRITICAL_GROUPS.items():
        g = [r for r in rows if pred(r["expected_intent"])]
        if g:
            crit[label] = _rate(g, ok)
            w(f"  {label:16} {_pct(*crit[label])}  ({crit[label][0]}/{crit[label][1]})")

    # -------------------------------------------------- difficulty
    w()
    w("Difficulty:")
    by_diff = defaultdict(list)
    for r in rows:
        by_diff[r["difficulty"]].append(r)
    for d in ("easy", "medium", "hard"):
        g = by_diff.get(d, [])
        if g:
            w(f"  {d:8} {_pct(*_rate(g, ok))}  ({sum(map(ok, g))}/{len(g)})")

    # -------------------------------------------------- escalation
    w()
    w("Escalation analysis:")
    escalated = [r for r in rows if r["pred_escalated"]]
    not_esc = [r for r in rows if r["pred_escalated"] is False]
    # Correct escalation: the intent was misclassified OR confidence was low,
    # and escalating bought a more capable model. Unnecessary: intent was right
    # and confident, yet it still escalated (pure cost, no benefit).
    unnecessary = [r for r in escalated if r["intent_ok"]
                   and (r["pred_confidence"] or 0) > cfg.thresholds.high]
    justified = [r for r in escalated if r not in unnecessary]
    under = [r for r in not_esc if not r["intent_ok"]]
    w(f"  escalated              : {_pct(len(escalated), len(rows))}  ({len(escalated)})")
    w(f"  justified escalation   : {_pct(len(justified), max(len(escalated),1))}  ({len(justified)})")
    w(f"  unnecessary escalation : {_pct(len(unnecessary), max(len(escalated),1))}  ({len(unnecessary)})")
    w(f"  under-escalation       : {_pct(len(under), len(rows))}  ({len(under)} wrong AND not escalated)")
    w(f"  never routed below tier: {_pct(*_rate(rows, lambda r: r['capability_ok']))}")

    # -------------------------------------------------- confidence calibration
    w()
    w("Confidence calibration (accuracy within each band):")
    bands = [(0.0, 0.3), (0.3, 0.6), (0.6, 0.85), (0.85, 0.95), (0.95, 1.01)]
    for lo, hi in bands:
        g = [r for r in rows if r["pred_confidence"] is not None
             and lo <= r["pred_confidence"] < hi]
        if g:
            mean = statistics.mean(r["pred_confidence"] for r in g)
            acc = sum(map(ok, g)) / len(g)
            gap = mean - acc
            w(f"  [{lo:.2f},{hi:.2f})  n={len(g):4}  mean_conf={mean:.2f}  "
              f"acc={acc:.2f}  gap={gap:+.2f}"
              f"{'  <-- OVERCONFIDENT' if gap > 0.15 else ''}")

    # -------------------------------------------------- model distribution
    w()
    w("Model distribution (what actually got selected):")
    dist = Counter(r["pred_model"] for r in rows)
    for model in ladder:
        n = dist.get(model, 0)
        w(f"  {model:16} {_pct(n, len(rows))}  ({n})")
    ranks = [r["pred_capability_rank"] for r in rows if r["pred_capability_rank"] is not None]
    w(f"  mean capability rank: {statistics.mean(ranks):.2f} "
      f"(0={ladder[0]} .. {len(ladder)-1}={ladder[-1]})")

    w()
    w("Classifier tier that answered:")
    for src, n in Counter(r["pred_source"] for r in rows).most_common():
        w(f"  {str(src):10} {_pct(n, len(rows))}  ({n})")

    lat = [r["pred_latency_ms"] for r in rows if r["pred_latency_ms"]]
    if lat:
        s = sorted(lat)
        w()
        w(f"Latency: p50 {s[len(s)//2]:.0f}ms  p95 {s[int(len(s)*.95)]:.0f}ms  "
          f"p99 {s[int(len(s)*.99)]:.0f}ms")

    # -------------------------------------------------- targets
    w()
    w("TARGET STATUS:")
    checks = {
        "Overall intent >=97%": (sum(map(ok, rows)) / len(rows), TARGETS["overall_intent"]),
        "Unseen >=95%": (sum(map(ok, unseen)) / len(unseen), TARGETS["unseen_intent"]),
        "Indic >=95%": (sum(map(ok, indic)) / len(indic), TARGETS["indic"]),
        "Cart >=98%": (crit["cart"][0] / crit["cart"][1], TARGETS["cart"]),
        "Price >=98%": (crit["price"][0] / crit["price"][1], TARGETS["price"]),
        "Unknown routing >=95%": (len(unk_routed) / len(unk), TARGETS["unknown"]),
        "Unknown precision >=95%": (precision, 0.95),
        "Unknown recall >=90%": (recall, 0.90),
        "Critical intents >=95%": (
            sum(map(ok, critical)) / len(critical), 0.95),
        "Tenglish >=90%": (
            sum(map(ok, by_lang.get("te-en", []))) / max(len(by_lang.get("te-en", [])), 1),
            0.90),
    }
    for label, (actual, target) in checks.items():
        status = "PASS" if actual >= target else "FAIL"
        w(f"  {label:24} {actual:6.1%}   {status}")

    # -------------------------------------------------- failure analysis
    w()
    w("FAILURE PATTERNS:")
    misses = [r for r in rows if not r["intent_ok"]]
    reasons = Counter(r["failure_reason"] for r in misses)
    for reason, n in reasons.most_common():
        w(f"  {reason:26} {n:4}  ({n / max(len(misses),1):5.1%} of misses)")

    w()
    w("10 WEAKEST INTENTS (min 8 cases):")
    by_intent = defaultdict(list)
    for r in rows:
        by_intent[r["expected_intent"]].append(r)
    weak = sorted(
        ((i, _rate(g, ok)) for i, g in by_intent.items() if len(g) >= 8),
        key=lambda kv: kv[1][0] / kv[1][1],
    )[:10]
    for intent, (h, n) in weak:
        w(f"  {intent:38} {_pct(h, n)}  ({h}/{n})")

    w()
    w("10 WEAKEST LANGUAGE x CATEGORY COMBINATIONS (min 8 cases):")
    combo = defaultdict(list)
    for r in rows:
        combo[(r["language"], r["category"])].append(r)
    weakc = sorted(
        ((k, _rate(g, ok)) for k, g in combo.items() if len(g) >= 8),
        key=lambda kv: kv[1][0] / kv[1][1],
    )[:10]
    for (lang, cat), (h, n) in weakc:
        w(f"  {lang:6} / {cat:18} {_pct(h, n)}  ({h}/{n})")

    # -------------------------------------------------- artefacts
    failures = [
        {
            "id": r["id"], "message": r["message"], "language": r["language"],
            "category": r["category"], "difficulty": r["difficulty"],
            "expected_intent": r["expected_intent"],
            "predicted_intent": r["pred_predicted_intent"],
            "expected_complexity": r["expected_complexity"],
            "predicted_complexity": r["pred_predicted_complexity"],
            "confidence": r["pred_confidence"],
            "expected_model": r["expected_model"],
            "selected_model": r["pred_model"],
            "capability_rank": r["pred_capability_rank"],
            "source": r["pred_source"],
            "escalation_reason": r["pred_escalation_reason"],
            "failure_reason": r["failure_reason"],
        }
        for r in misses
    ]
    FULL.write_text(json.dumps({
        "summary": {
            "total": len(rows),
            "overall_intent_accuracy": sum(map(ok, rows)) / len(rows),
            "unseen_intent_accuracy": sum(map(ok, unseen)) / len(unseen),
            "holdout_accuracy": sum(map(ok, holdout)) / len(holdout),
            "model_choice_accuracy": sum(1 for r in rows if r["model_ok"]) / len(rows),
            "capability_floor_respected": sum(1 for r in rows if r["capability_ok"]) / len(rows),
            "capability_ladder": ladder,
            "tiers": {t.value: m for t, m in cfg.tiers.items()},
        },
        "targets": {k: {"actual": a, "target": t, "pass": a >= t}
                    for k, (a, t) in checks.items()},
        "by_language": {l: dict(zip(("hits", "total"), _rate(g, ok)))
                        for l, g in by_lang.items()},
        "by_intent": {i: dict(zip(("hits", "total"), _rate(g, ok)))
                      for i, g in by_intent.items()},
        "unknown_label_accuracy": sum(map(ok, unk)) / len(unk),
        "unknown_precision": precision,
        "unknown_recall": recall,
        "routing_equivalent_accuracy": len(routing_equiv) / len(rows),
        "critical_intent_accuracy": sum(map(ok, critical)) / len(critical),
        "unknown_routed_to_floor": len(unk_routed) / len(unk),
        "failure_reasons": dict(reasons),
        "model_distribution": dict(dist),
        "source_distribution": dict(Counter(r["pred_source"] for r in rows)),
        "failures": failures,
    }, ensure_ascii=False, indent=2))

    REPORT.write_text("\n".join(L) + "\n")
    w()
    w(f"(wrote {REPORT.name} and {FULL.name}; {len(failures)} failures recorded)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
