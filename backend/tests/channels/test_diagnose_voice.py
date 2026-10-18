"""`python -m app.diagnose voice` — what happened to every voice note?

⚠️ "VOICE IS NOT WORKING" HAS FOUR UNRELATED CAUSES AND THEY ALL LOOK THE SAME
TO A DINER. A switch is off; the Deepgram key is missing; the language pair
cannot hear what they said; or the inbox worker is dead and nothing at all is
being answered. Each one produces either silence or the same apology, and the
evidence lives in production Postgres — which the person asking cannot reach
(§176).

⚠️ THE ONE THIS FILE GUARDS HARDEST IS THE HEARTBEAT. The obvious way to
report "is the worker alive" is `observability.stale_loops()`, and it cannot
work here: the beat lives in the API process's memory and the task runs in a
SEPARATE process under `docker compose exec`, so `_BEATS` is always empty and
every run would report a healthy loop. That is §235's fault exactly — a
diagnostic that cannot tell "absent" from "fine", and says "fine". The age of
the oldest unfinished row answers the same question from state that survives a
restart.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.diagnose import _voice
from app.models.inbound import InboundMessage

from .conftest import *  # noqa: F401,F403 — db, sessions, restaurant fixtures


@pytest.fixture(autouse=True)
def _one_session(db: AsyncSession, monkeypatch):
    """⚠️ PATCHED ON `app.core.db`, NOT ON `app.diagnose`.

    Every task in that file imports its session factory INSIDE the function so
    that this works; a module-level binding would quietly open the real
    `DATABASE_URL` instead, and would not fail while doing it. The lesson
    `test_diagnose_login` records.
    """
    from contextlib import asynccontextmanager

    import app.core.db as core_db

    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr(core_db, "SessionLocal", _session)


@pytest.fixture(autouse=True)
def _switched_on(monkeypatch):
    """Voice fully configured, so each test turns off only what it is about."""
    monkeypatch.setattr(settings, "inbound_queue_enabled", True)
    monkeypatch.setattr(settings, "voice_ordering_enabled", True)
    monkeypatch.setattr(settings, "deepgram_api_key", "test-deepgram")
    monkeypatch.setattr(settings, "deepgram_language", "multi")


async def _note(db: AsyncSession, identifier: str, **over) -> InboundMessage:
    now = datetime.now(UTC)
    row = InboundMessage(
        **{
            "provider_message_id": identifier,
            "provider": "meta_cloud",
            "partition": "p",
            "payload_encrypted": "",
            "kind": "audio",
            "status": "done",
            "created_at": now,
            "available_at": now,
            "completed_at": now,
            **over,
        }
    )
    db.add(row)
    await db.commit()
    return row


async def test_the_switches_are_reported_before_any_count(db, capsys):
    """⚠️ ZERO HAS TWO MEANINGS AND THE ORDER IS WHAT SAYS WHICH.

    "No voice notes this week" reads as a quiet week or as a dead feature
    depending entirely on three env vars, and §126 made the same argument for
    putting them on the tab beside the counts rather than below them.
    """
    assert await _voice() == 0
    out = capsys.readouterr().out
    assert out.index("COULD A VOICE NOTE WORK AT ALL") < out.index("VOICE NOTES IN")
    assert "VOICE_ORDERING_ENABLED  true" in out
    assert "set (13 chars)" in out


async def test_a_closed_switch_is_named_and_exits_nonzero(db, monkeypatch, capsys):
    monkeypatch.setattr(settings, "voice_ordering_enabled", False)
    assert await _voice() == 1
    out = capsys.readouterr().out
    assert "VOICE_ORDERING_ENABLED  FALSE" in out
    assert "every voice note is refused" in out


async def test_a_missing_key_is_named_without_printing_it(db, monkeypatch, capsys):
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    assert await _voice() == 1
    out = capsys.readouterr().out
    assert "DEEPGRAM_API_KEY        UNSET" in out
    assert "test-deepgram" not in out


async def test_the_key_is_never_printed_when_it_is_set(db, capsys):
    """Presence and length, never the value — the rule the whole file follows."""
    await _voice()
    assert "test-deepgram" not in capsys.readouterr().out


async def test_outcomes_are_split_into_heard_refused_and_in_flight(db, capsys):
    await _note(db, "heard")
    await _note(db, "refused", error="unclear_audio")
    await _note(db, "parked", status="needs_review", error="processing_error")
    await _note(db, "waiting", status="pending", completed_at=None)

    await _voice()
    out = capsys.readouterr().out
    assert "arrived               4" in out
    assert "transcribed           1" in out
    # A parked row ENDED, and it ended with a reason, so it is a refusal.
    assert "refused               2" in out
    assert "still in flight       1" in out


async def test_a_retried_then_successful_note_is_not_counted_as_refused(db, capsys):
    """⚠️ `error` IS WHY A ROW ENDED, NOT A LOG OF ITS ATTEMPTS (§126).

    `inbox._process` clears it on the success path precisely so that a note
    which failed once with `provider_unavailable` and then worked does not read
    here as a failure.
    """
    await _note(db, "second-try", attempts=2, error=None)
    await _voice()
    out = capsys.readouterr().out
    assert "transcribed           1" in out
    assert "refused               0" in out


async def test_each_refusal_reason_is_translated(db, capsys):
    await _note(db, "a", error="unclear_audio")
    await _voice()
    out = capsys.readouterr().out
    assert "unclear_audio" in out
    # The reason strings are `VoiceError` identifiers. Accurate, and not what
    # somebody reading this at 1am needs.
    assert "Tenglish fails here" in out


async def test_a_typed_message_is_not_counted_as_a_voice_note(db, capsys):
    """⚠️ `kind = 'audio'`, NOT `kind != 'text'` — and null is neither (§126).

    Every row enqueued before migration `f2a7c41d9b06` has a null kind, so a
    window reaching past that deploy under-counts rather than mis-counts.
    """
    await _note(db, "typed", kind="text")
    await _note(db, "ancient", kind=None)
    await _voice()
    assert "arrived               0" in capsys.readouterr().out


async def test_a_stalled_queue_is_reported_from_the_data(db, capsys):
    """The heartbeat this process cannot see, asked of rows instead."""
    await _note(
        db,
        "stuck",
        status="pending",
        completed_at=None,
        created_at=datetime.now(UTC) - timedelta(minutes=40),
    )
    await _voice()
    out = capsys.readouterr().out
    assert "NOTHING IS DRAINING" in out
    assert "40m old" in out


async def test_a_fresh_pending_row_is_not_a_stalled_queue(db, capsys):
    await _note(db, "just-arrived", status="pending", completed_at=None)
    await _voice()
    assert "NOTHING IS DRAINING" not in capsys.readouterr().out


async def test_an_empty_queue_does_not_claim_the_worker_is_healthy(db, capsys):
    """⚠️ THE CLAIM THIS REPORT IS NOT ENTITLED TO MAKE.

    No backlog is not evidence of a working loop — it is the absence of
    evidence either way, and §235's whole lesson is that a diagnostic which
    rounds that to "fine" sends somebody to look somewhere else.
    """
    out = (await _voice(), capsys.readouterr().out)[1]
    assert "no backlog to prove itself" in out
    assert "NOTHING IS DRAINING" not in out


async def test_the_parking_lot_is_not_windowed(db, capsys):
    """⚠️ A ROW PARKED THREE WEEKS AGO IS STILL PARKED (§126).

    Hiding it because the reader picked 7 days is how `needs_review` stayed
    invisible in the first place, and each one is a diner never answered.
    """
    await _note(
        db,
        "old-parked",
        status="needs_review",
        error="processing_error",
        created_at=datetime.now(UTC) - timedelta(days=30),
        completed_at=datetime.now(UTC) - timedelta(days=30),
    )
    await _voice()
    out = capsys.readouterr().out
    assert "needs_review          1" in out
    assert "never answered" in out
    # ...and the 7-day window still excludes it from the counts above.
    assert "arrived               0" in out


async def test_each_kitchen_shows_which_language_is_tried_first(
    db, restaurant, capsys
):
    """⚠️ THE SETTING NOBODY CAN SEE, AND THE GAP IT HIDES.

    `Restaurant.voice_language` decides which Deepgram request is made FIRST,
    and NULL means "follow `DEEPGRAM_LANGUAGE`". A report that printed only the
    deployment default would be right about the default and wrong about the
    kitchen.
    """
    restaurant.voice_language = None
    await db.commit()
    await _voice()
    out = capsys.readouterr().out
    assert "WHICH LANGUAGE IS TRIED FIRST" in out
    assert "multi  (follows DEEPGRAM_LANGUAGE)" in out

    restaurant.voice_language = "te"
    await db.commit()
    await _voice()
    assert "te" in capsys.readouterr().out


async def test_the_refusals_are_dated_not_only_counted(db, capsys):
    """⚠️ A REASON WITHOUT A DATE CANNOT SAY "ALREADY FIXED" FROM "STILL BROKEN".

    The first production run of this report said `2 not_enabled` against a
    switch reading `true` — right about both, and unable to resolve the only
    question that mattered: whether those refusals predated the deploy that
    corrected the switch.
    """
    await _note(
        db,
        "old-refusal",
        error="not_enabled",
        created_at=datetime.now(UTC) - timedelta(days=3),
        completed_at=datetime.now(UTC) - timedelta(days=3),
    )
    await _note(db, "worked-today")

    await _voice()
    out = capsys.readouterr().out
    day = f"{datetime.now(UTC):%Y-%m-%d}"
    assert "DAY BY DAY" in out
    assert f"{day}  arrived 1, refused 0" in out
    old = f"{datetime.now(UTC) - timedelta(days=3):%Y-%m-%d}"
    assert f"{old}  arrived 1, refused 1" in out


async def test_no_day_breakdown_when_nothing_arrived(db, capsys):
    await _voice()
    assert "DAY BY DAY" not in capsys.readouterr().out
