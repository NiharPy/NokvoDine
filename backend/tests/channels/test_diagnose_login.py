"""`python -m app.diagnose login` — why did an owner get no sign-in code?

⚠️ THE ROUTE CANNOT TELL THEM AND MUST NOT. `/whatsapp/request` answers an
identical 202 for a known number, an unknown one and a delivery failure, so
that it cannot be used to discover which phone numbers run restaurants on
NOKVO. That is the right call, and its cost is that the person who got no code
has nothing to go on and neither does anybody helping them.

Three causes, indistinguishable from outside and distinguishable only here:

    1. the number matched no `owner_phone`   no row, no send, no error
    2. the send was refused                  a row, and Meta's own words
    3. the send was ACCEPTED and dropped     a row, accepted, never delivered

⚠️ CAUSE 3 LOOKS LIKE SUCCESS FROM INSIDE, which is why it gets three tests.
`accepted_at` is Graph returning 200 — queued, not delivered. On 2026-08-27 a
WABA with no currency configured accepted every code and delivered none, and
the database showed a green tick for codes nobody received.

⚠️ AND CAUSE 1 LEAVES NOTHING BEHIND ANYWHERE. An absence of rows is not
evidence that sending is broken; it is evidence that nothing was ever asked to
send, which is the opposite conclusion and the one somebody chasing a blocked
WABA would never reach on their own.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.diagnose import _login
from app.models.login_code import LoginCode
from app.models.restaurant import Restaurant

from .conftest import *  # noqa: F401,F403 — db, sessions, restaurant fixtures

OWNER = "917816002797"


@pytest.fixture(autouse=True)
def _one_session(db: AsyncSession, monkeypatch):
    """⚠️ PATCHED ON `app.core.db`, NOT ON `app.diagnose`.

    Every task in that file imports its dependencies INSIDE the function, so
    the module attribute is re-read at call time and patching the diagnose
    module does nothing. It does not fail loudly either — the task quietly
    opens the real `DATABASE_URL`. The lesson `test_diagnose_riders` records.
    """
    from contextlib import asynccontextmanager

    import app.core.db as core_db

    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr(core_db, "SessionLocal", _session)


@pytest.fixture
async def owner(db: AsyncSession, restaurant: Restaurant) -> Restaurant:
    restaurant.owner_phone = OWNER
    await db.commit()
    return restaurant


async def _code(db: AsyncSession, restaurant: Restaurant, **over) -> LoginCode:
    now = datetime.now(UTC)
    row = LoginCode(
        phone=OWNER,
        restaurant_id=restaurant.id,
        code_hash="x" * 64,
        expires_at=now + timedelta(minutes=10),
        created_at=now - timedelta(minutes=30),
        sent_from="platform",
    )
    for key, value in over.items():
        setattr(row, key, value)
    db.add(row)
    await db.commit()
    return row


async def _run(capsys) -> tuple[int, str]:
    code = await _login()
    return code, capsys.readouterr().out


# ------------------------------------------------------------- cause 1


async def test_no_rows_is_an_answer_not_an_empty_result(capsys, owner):
    """⚠️ THE CONCLUSION IS THE OPPOSITE OF THE OBVIOUS ONE. A request that
    reaches the route always writes a row before it sends anything, so no row
    means nothing was ever asked to send — not that sending is broken."""
    code, out = await _run(capsys)

    assert code == 1
    assert "none." in out
    assert "ALWAYS WRITES A ROW" in out
    assert "does not match any `owner_phone`" in out


async def test_a_restaurant_with_no_owner_phone_can_never_be_signed_in_to(
    capsys, db, restaurant
):
    """Nobody can sign in to it and nothing anywhere says so — the request is
    answered 202 exactly like a valid one."""
    code, out = await _run(capsys)

    assert code == 1
    assert "owner_phone NOT SET" in out
    assert "NOBODY can sign in to it" in out


# ------------------------------------------------------------- cause 2


async def test_a_refused_send_prints_metas_own_words(capsys, db, owner):
    """Meta's failure text is an instruction addressed to whoever has to fix
    it. A paraphrase loses the specificity — README §2's rule."""
    now = datetime.now(UTC)
    await _code(db, owner, failed_at=now,
                last_error="your WhatsApp Business account currency is not "
                           "configured")

    code, out = await _run(capsys)

    assert code == 1
    assert "FAILED" in out
    assert "currency is not configured" in out
    assert "were refused outright" in out


async def test_a_code_that_reached_no_sender_at_all_is_distinct(capsys, db, owner):
    """Written down and never handed to a number: every sender in the chain was
    unusable. A different fault from a refusal, and a different fix."""
    await _code(db, owner, sent_from=None)

    code, out = await _run(capsys)

    assert code == 1
    assert "NEVER SENT" in out
    assert "never reached a sender at all" in out


# ------------------------------------------------------------- cause 3


async def test_accepted_and_never_delivered_is_not_reported_as_success(
    capsys, db, owner
):
    """⚠️ THE 2026-08-27 TRAP. Graph returned 200 and the handset got nothing.
    `accepted_at` is queued, not delivered, and only a `delivered` status
    webhook sets `delivered_at`."""
    now = datetime.now(UTC)
    await _code(db, owner, accepted_at=now - timedelta(minutes=40))

    code, out = await _run(capsys)

    assert code == 1
    assert "accepted, NOT DELIVERED" in out
    assert "An acknowledgement is not evidence" in out
    assert "diagnose platform" in out


async def test_a_code_accepted_seconds_ago_is_still_in_flight(capsys, db, owner):
    """⚠️ NOT EVERY UNDELIVERED CODE IS A FAULT. A status webhook arrives
    seconds to minutes later; flagging one that was accepted just now would
    make this task cry wolf on every healthy sign-in."""
    now = datetime.now(UTC)
    await _code(db, owner, accepted_at=now - timedelta(seconds=20))

    code, out = await _run(capsys)

    assert "in flight" in out
    assert "NOT DELIVERED" not in out


async def test_a_delivered_code_is_clean(capsys, db, owner):
    now = datetime.now(UTC)
    await _code(db, owner, accepted_at=now - timedelta(minutes=5),
                delivered_at=now - timedelta(minutes=4))

    code, out = await _run(capsys)

    assert code == 0
    assert "DELIVERED" in out
    assert "the number they are typing is not the one on their restaurant" in out


# --------------------------------------------------------------- the log


async def test_a_phone_number_is_never_printed_in_full(capsys, db, owner):
    """⚠️ THIS REPORT IS READ IN A WORKFLOW LOG, which anyone who can dispatch
    one can read. The owner's mobile is the credential the whole sign-in rests
    on. Four digits is enough to recognise your own number and not enough to be
    it — the same care `send-errors` takes with a diner's message body."""
    now = datetime.now(UTC)
    await _code(db, owner, delivered_at=now)

    code, out = await _run(capsys)

    assert OWNER not in out
    assert "78160" not in out
    assert "••••2797" in out
