"""The ceiling on what a day may cost.

⚠️ A RATE LIMIT DOES NOT BOUND A BILL, AND THAT IS THE WHOLE REASON THIS
EXISTS. `/api/chat` is unauthenticated by design (README §31) and spends real
Azure tokens per call. 600 calls an hour — the existing global ceiling — is an
unremarkable traffic graph attached to an invoice nobody authorised.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core import limits
from app.core.config import settings
from app.models import LLMCall

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh_cache():
    limits._reset()  # noqa: SLF001
    yield
    limits._reset()  # noqa: SLF001


async def _spend(db, tokens: int, *, hours_ago: float = 0.0) -> None:
    db.add(
        LLMCall(
            model="nano",
            deployment="nano-deploy",
            prompt_tokens=tokens,
            completion_tokens=0,
            status="ok",
            created_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        )
    )
    await db.commit()


async def test_an_ordinary_day_is_allowed(db, monkeypatch):
    monkeypatch.setattr(settings, "llm_daily_token_cap", 1_000)
    await _spend(db, 100)

    assert await limits.within_daily_budget(db) is True


async def test_a_runaway_is_refused(db, monkeypatch):
    monkeypatch.setattr(settings, "llm_daily_token_cap", 1_000)
    await _spend(db, 1_200)

    assert await limits.within_daily_budget(db) is False


async def test_yesterday_does_not_count_against_today(db, monkeypatch):
    """⚠️ A ROLLING 24 HOURS, NOT A CALENDAR DAY. A midnight reset would hand an
    attacker a fresh budget at a time they can predict."""
    monkeypatch.setattr(settings, "llm_daily_token_cap", 1_000)
    await _spend(db, 5_000, hours_ago=30)

    assert await limits.within_daily_budget(db) is True


async def test_both_halves_of_a_call_are_counted(db, monkeypatch):
    """Prompt tokens are billed too, and on this product they dominate — the
    grounding block carries a whole search result."""
    monkeypatch.setattr(settings, "llm_daily_token_cap", 1_000)
    db.add(
        LLMCall(model="nano", deployment="d", prompt_tokens=600,
                completion_tokens=600, status="ok")
    )
    await db.commit()

    assert await limits.within_daily_budget(db) is False


async def test_a_zero_cap_disables_it(db, monkeypatch):
    """An explicit off switch, for a deployment that would rather be billed
    than refuse."""
    monkeypatch.setattr(settings, "llm_daily_token_cap", 0)
    await _spend(db, 10_000_000)

    assert await limits.within_daily_budget(db) is True


async def test_it_fails_open_when_the_count_cannot_be_read(monkeypatch):
    """⚠️ A DATABASE HICCUP MUST NOT SILENCE EVERY CONVERSATION ON THE PLATFORM
    to protect a budget nowhere near its ceiling. The cap defends against a
    runaway, and a runaway lasts far longer than one failed read."""
    monkeypatch.setattr(settings, "llm_daily_token_cap", 1_000)

    class Broken:
        async def scalar(self, *_a, **_k):
            raise RuntimeError("database gone")

    assert await limits.within_daily_budget(Broken()) is True


async def test_the_total_is_cached(db, monkeypatch):
    """⚠️ THIS RUNS ON THE BUSIEST UNAUTHENTICATED PATH. A `SUM()` per request
    would make the defence cost more than the attack."""
    monkeypatch.setattr(settings, "llm_daily_token_cap", 10_000)
    await _spend(db, 100)
    first = await limits.tokens_today(db)

    await _spend(db, 5_000)

    assert await limits.tokens_today(db) == first, "served from cache"
