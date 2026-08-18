"""Tier 0 — exact-match lookup. No network, no model, microseconds.

This is a *cache*, not a classifier. It only answers when the normalized
message is character-for-character one of the labelled exemplars, so it cannot
guess and cannot drift from the semantic tiers: every answer it gives is one a
human already labelled.

That distinction matters given the spec forbids keyword classification. Nothing
here inspects keywords or substrings — "add two biryanis and tell me my last
order" does not match the exemplar "add two chicken biryanis" and falls
straight through to the semantic tiers.

Worth it because greetings and "menu" are a large share of real WhatsApp
traffic, and paying an embedding call for "hi" is waste.
"""

from __future__ import annotations

from app.router.exemplars import all_exemplars
from app.router.normalize import normalize
from app.router.schemas import Classification


def _build_index() -> dict[str, str]:
    """normalized exemplar -> intent value.

    An exemplar appearing under two intents is dropped rather than resolved
    arbitrarily: an ambiguous surface form is exactly what the semantic tiers
    are for.
    """
    seen: dict[str, str] = {}
    conflicts: set[str] = set()

    for text, intent in all_exemplars():
        key = normalize(text)
        if not key:
            continue
        if key in seen and seen[key] != intent.value:
            conflicts.add(key)
        seen[key] = intent.value

    for key in conflicts:
        seen.pop(key, None)
    return seen


class FastPathClassifier:
    """Deterministic, offline, and always safe to enable."""

    name = "fastpath"

    def __init__(self, confidence: float = 0.99) -> None:
        self._index = _build_index()
        # Not 1.0: an exact match on a short exemplar is strong evidence, not
        # proof, and leaving headroom keeps the confidence scale honest.
        self._confidence = confidence

    async def classify(self, text: str, language: str) -> Classification | None:
        from app.router.taxonomy import Intent

        hit = self._index.get(normalize(text))
        if hit is None:
            return None

        intent = Intent(hit)
        return Classification(
            intent=intent,
            confidence=self._confidence,
            source="fastpath",
            intents=[intent],
            constraint_count=0,
            language=language,
        )

    def __len__(self) -> int:
        return len(self._index)
