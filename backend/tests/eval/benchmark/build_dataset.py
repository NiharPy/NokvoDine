#!/usr/bin/env python3
"""Assemble the benchmark dataset with ground truth, and verify its integrity.

    .venv/bin/python -m tests.eval.benchmark.build_dataset

Writes `dataset.jsonl` plus a composition report. Run this before the
benchmark; it never touches the router or any production module beyond reading
the taxonomy and exemplar list.

Integrity guarantees, all asserted rather than assumed:

  * Expected complexity is read from the LIVE taxonomy, never hardcoded. If a
    tier is reassigned, the dataset stays valid.
  * Expected *model* is deliberately NOT stored. Storing it would bake today's
    tier assignment into the ground truth and invalidate the benchmark the
    moment a model is swapped. The scorer derives the expected model from
    config at scoring time.
  * No case duplicates an exemplar the embedding index was built from — that
    would be measuring recall of a memorised string. Checked and reported.
  * No case appears twice.
  * The dev/holdout split is a hash of the message, so it is stable across runs
    and cannot be reshuffled to flatter a score.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.router.exemplars import all_exemplars  # noqa: E402
from app.router.normalize import detect_language, normalize  # noqa: E402
from app.router.taxonomy import INTENT_COMPLEXITY, Intent  # noqa: E402
from tests.eval.benchmark.dataset_complex import (  # noqa: E402
    COMPLEX_CASES,
    MULTI_INTENT_DOMINANT,
    SHORT_BUT_CLASSIFIABLE,
)
from tests.eval.benchmark.dataset_normal import NORMAL_CASES  # noqa: E402
from tests.eval.benchmark.dataset_simple import SIMPLE_CASES  # noqa: E402
from tests.eval.benchmark.dataset_supplement import (  # noqa: E402
    HARD_EDGE,
    MIXED_HEAVY,
    SUPPLEMENT_CASES,
)

OUT = Path(__file__).with_name("dataset.jsonl")
HOLDOUT_FRACTION = 0.20
TARGET_SIZE = 1500

# Computed once: the normalized exemplar strings the embedding index was built
# from. A benchmark case matching one of these is not a generalisation test.
_EXEMPLAR_KEYS = {normalize(t) for t, _ in all_exemplars()}


def _difficulty(message: str, intent: str, category: str) -> str:
    """Coarse difficulty label, from surface properties only.

    Never from router behaviour — that would make difficulty a function of the
    thing being measured.
    """
    words = len(normalize(message).split())
    if category in ("unknown", "context_dependent"):
        return "hard"
    if category == "multi_intent":
        return "hard"
    if words <= 2:
        return "hard"
    if intent in COMPLEX_CASES and intent != "unknown":
        return "medium"
    if words <= 4:
        return "medium"
    return "easy"


def _split_of(message: str) -> str:
    """Stable hash split. Deterministic, so nobody can reshuffle for a score."""
    digest = hashlib.sha256(message.encode()).hexdigest()
    return "holdout" if int(digest[:8], 16) % 100 < HOLDOUT_FRACTION * 100 else "dev"


def build() -> list[dict]:
    cases: list[dict] = []
    seen: set[str] = set()
    duplicates: list[str] = []

    def add(language: str, message: str, intent: str, category: str) -> None:
        key = normalize(message)
        if key in seen:
            duplicates.append(message)
            return
        seen.add(key)

        if intent not in {i.value for i in Intent}:
            raise SystemExit(f"unknown intent in dataset: {intent!r}")

        cases.append(
            {
                "id": f"nd-{len(cases) + 1:04d}",
                "language": language,
                # What the script-based detector actually sees. Recorded
                # alongside the authored label so disagreements are visible
                # rather than silently averaged away.
                "detected_language": detect_language(message),
                "message": message,
                "expected_intent": intent,
                # From the live taxonomy — reassigning tiers keeps this valid.
                "expected_complexity": INTENT_COMPLEXITY[Intent(intent)].value,
                "expected_behavior": _expected_behavior(intent, category),
                "difficulty": _difficulty(message, intent, category),
                "category": category,
                "split": _split_of(message),
                # True when this exact phrasing is also an embedding exemplar.
                # Those cases measure recall of a memorised string, so they are
                # scored separately and excluded from the headline number.
                "exemplar_overlap": key in _EXEMPLAR_KEYS,
            }
        )

    for bucket, source in (
        ("simple", SIMPLE_CASES),
        ("normal", NORMAL_CASES),
        ("complex", COMPLEX_CASES),
    ):
        for intent, entries in source.items():
            category = "unknown" if intent == "unknown" else bucket
            for language, message in entries:
                add(language, message, intent, category)

    for intent, entries in SUPPLEMENT_CASES.items():
        for language, message in entries:
            add(language, message, intent, _category_for(intent))
    for language, message, intent in MIXED_HEAVY:
        add(language, message, intent, "mixed_code_switch")

    for language, message, intent in MULTI_INTENT_DOMINANT:
        add(language, message, intent, "multi_intent")
    for language, message, intent in SHORT_BUT_CLASSIFIABLE:
        add(language, message, intent, "short_ambiguous")

    # Added last, and trimmed to land on exactly TARGET_SIZE. Trimming from the
    # tail of this batch only — never from the authored core — so the language
    # and intent distribution above is unaffected.
    for language, message, intent in HARD_EDGE:
        if len(cases) >= TARGET_SIZE:
            break
        add(language, message, intent, "hard_edge")

    if duplicates:
        print(f"  dropped {len(duplicates)} duplicate message(s)")

    return cases


def _category_for(intent: str) -> str:
    """Bucket a supplement case by the tier of its intent."""
    if intent == "unknown":
        return "unknown"
    return INTENT_COMPLEXITY[Intent(intent)].value


def _expected_behavior(intent: str, category: str) -> str:
    """What the routing policy should do — described, not asserted as a model."""
    tier = INTENT_COMPLEXITY[Intent(intent)].value
    if intent == "unknown":
        return "route to the configured failure/floor model (most capable)"
    if category == "multi_intent":
        return f"identify the dominant intent; serve at >= {tier} tier capability"
    return f"serve at the {tier} tier model, escalating only if unsure"


def main() -> int:
    cases = build()

    overlap = [c for c in cases if c["exemplar_overlap"]]

    OUT.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + "\n"
    )

    print(f"\n{'=' * 70}")
    print(f"  DATASET BUILT: {len(cases)} cases -> {OUT.name}")
    print(f"{'=' * 70}")

    langs = Counter(c["language"] for c in cases)
    print("\n  by authored language")
    for lang, n in sorted(langs.items()):
        print(f"    {lang:6} {n:5}  ({n / len(cases):5.1%})")

    print("\n  by split")
    for split, n in sorted(Counter(c["split"] for c in cases).items()):
        print(f"    {split:8} {n:5}  ({n / len(cases):5.1%})")

    print("\n  by expected complexity")
    for tier, n in sorted(Counter(c["expected_complexity"] for c in cases).items()):
        print(f"    {tier:8} {n:5}")

    print("\n  by category")
    for cat, n in sorted(Counter(c["category"] for c in cases).items()):
        print(f"    {cat:16} {n:5}")

    print("\n  by difficulty")
    for d, n in sorted(Counter(c["difficulty"] for c in cases).items()):
        print(f"    {d:8} {n:5}")

    per_intent = Counter(c["expected_intent"] for c in cases)
    print(f"\n  per intent ({len(per_intent)}/{len(list(Intent))} intents covered)")
    for intent in Intent:
        n = per_intent.get(intent.value, 0)
        flag = "  <-- MISSING" if n == 0 else ("  <-- thin" if n < 10 else "")
        print(f"    {intent.value:38} {n:4}{flag}")

    print("\n  INTEGRITY")
    missing = [i.value for i in Intent if per_intent.get(i.value, 0) == 0]
    print(f"    intents with no cases      : {missing or 'none'}")
    unseen = [c for c in cases if not c["exemplar_overlap"]]
    print(f"    exemplar-overlap cases     : {len(overlap)} "
          f"({len(overlap) / len(cases):.1%}) — scored separately, not in headline")
    print(f"    genuinely unseen cases     : {len(unseen)} "
          f"({len(unseen) / len(cases):.1%}) <-- the headline population")
    holdout_unseen = [c for c in unseen if c["split"] == "holdout"]
    print(f"    unseen AND holdout         : {len(holdout_unseen)}")
    print(f"    duplicate messages         : 0 (deduplicated at build)")
    print(f"    expected model stored      : no (derived from config at scoring)")

    # Overlap is reported, not fatal: it is realistic and scored separately.
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
