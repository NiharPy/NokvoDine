"""Shared fixtures.

The whole offline suite runs with no network and no Azure credentials. The
embedding and LLM tiers are replaced by stubs driven from the same exemplar
file the real index is built from, so the tests exercise the real policy,
config, taxonomy and orchestration code — only the two network calls are faked.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.router.config import load_config  # noqa: E402
from app.router.exemplars import all_exemplars  # noqa: E402
from app.router.normalize import normalize  # noqa: E402
from app.router.schemas import Classification  # noqa: E402
from app.router.taxonomy import Intent  # noqa: E402


@pytest.fixture(autouse=True)
def _fake_courier_available():
    """The offline suite dispatches through `FakeCourier`.

    ⚠️ HERE RATHER THAN IN THE PRODUCTION DEFAULT, which is where it used to
    live. A courier that books nothing and reports success is exactly the right
    thing for a test and exactly the wrong thing for a kitchen — see
    `app/core/config.py:delivery_providers_enabled`. A test dependency belongs
    in a fixture; the moment it is a default, production runs on it.
    """
    from app.core.config import settings

    original = list(settings.delivery_providers_enabled)
    if "fake" not in original:
        settings.delivery_providers_enabled = [*original, "fake"]
    yield
    settings.delivery_providers_enabled = original


@pytest.fixture(scope="session")
def config():
    return load_config()


class StubEmbeddingClassifier:
    """Token-overlap nearest-neighbour over the real exemplars.

    Not a real embedder — it cannot judge semantics. It exists so the tier
    ordering, confidence banding and escalation logic can be tested
    deterministically and offline. Semantic accuracy is what the live eval
    harness in `tests/eval/` measures.
    """

    name = "embedding"

    def __init__(self, confidence: float = 0.95) -> None:
        self._pairs = [(normalize(t), i) for t, i in all_exemplars()]
        self._confidence = confidence

    async def classify(self, text: str, language: str) -> Classification | None:
        query = set(normalize(text).split())
        if not query:
            return None

        best_intent, best_score = None, 0.0
        for exemplar, intent in self._pairs:
            tokens = set(exemplar.split())
            if not tokens:
                continue
            overlap = len(query & tokens) / len(query | tokens)
            if overlap > best_score:
                best_intent, best_score = intent, overlap

        if best_intent is None or best_score == 0.0:
            return None

        return Classification(
            intent=best_intent,
            confidence=self._confidence,
            source="embedding",
            intents=[best_intent],
            language=language,
        )


class ScriptedClassifier:
    """Returns a fixed Classification. For testing exact policy paths."""

    def __init__(self, name: str, result: Classification | None) -> None:
        self.name = name
        self._result = result

    async def classify(self, text: str, language: str) -> Classification | None:
        return self._result


class BrokenClassifier:
    """Always raises, to prove a failing tier degrades instead of propagating."""

    def __init__(self, name: str = "broken") -> None:
        self.name = name

    async def classify(self, text: str, language: str) -> Classification | None:
        raise RuntimeError(f"{self.name} is down")


@pytest.fixture
def stub_embedding():
    return StubEmbeddingClassifier()


@pytest.fixture
def make_classification():
    def _make(
        intent: Intent,
        confidence: float = 0.95,
        intents: list[Intent] | None = None,
        constraint_count: int = 0,
        language: str = "en",
        source: str = "embedding",
    ) -> Classification:
        return Classification(
            intent=intent,
            confidence=confidence,
            source=source,  # type: ignore[arg-type]
            intents=intents or [intent],
            constraint_count=constraint_count,
            language=language,
        )

    return _make
