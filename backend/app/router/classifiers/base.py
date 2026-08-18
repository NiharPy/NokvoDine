"""Classifier protocol.

Every tier answers the same question and may decline. Returning None means
"I have no opinion" — it is not an error, and the next tier gets a turn.
Raising means the tier is broken, which the service records and moves past.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.router.schemas import Classification


@runtime_checkable
class Classifier(Protocol):
    name: str

    async def classify(self, text: str, language: str) -> Classification | None: ...
