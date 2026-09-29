"""The `bot` report, on a gate that has already reopened.

⚠️ **THIS IS TESTED BECAUSE THE REPORT IS WHAT GETS BELIEVED.** It runs on the
droplet against production and its output is the only view anybody has of that
data, so a report that says "0 paused" about a conversation the bot refused to
answer nine minutes ago sends somebody hunting a switch that was never off.

That is not hypothetical. On 2026-09-29 five messages went unanswered; the
report ran at 05:30:50 UTC, twelve seconds after the pause covering them
lapsed, printed `conversations paused 0 active`, and named `bot_enabled` as the
likeliest cause — while its own audit trail showed the switch had been ON for
four of the five. `gate.pause` writes a timestamp and nothing sweeps it, so the
evidence was in the row the whole time; the report filtered it out.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.diagnose import _LAPSED_WINDOW, _bot, _span
from app.messaging import gate
from app.models.messaging import DinerSession, MessageStatus, ProcessedMessage
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

pytestmark = pytest.mark.asyncio

DINER = "919000000077"


@pytest.fixture(autouse=True)
def _point_at_the_test_database(monkeypatch, sessions):
    """`_bot` opens its own session, as every diagnose task does.

    ⚠️ PATCHED ON `app.diagnose`, NOT ON `app.core.db`. `_bot` predates the
    later tasks and binds `SessionLocal` with a module-level import, so it
    holds its own reference — `test_diagnose_fulfilment.py` can patch
    `core_db` only because `_fulfilment` imports it inside the function. Both
    are patched here so this keeps working if `_bot` is ever moved to the
    later shape.
    """
    import app.core.db as core_db
    import app.diagnose as diagnose

    monkeypatch.setattr(core_db, "SessionLocal", sessions)
    monkeypatch.setattr(diagnose, "SessionLocal", sessions)


@pytest.fixture
async def account(db, restaurant) -> WhatsAppAccount:
    """A tenant with every gate open, so a closed one is the only finding."""
    row = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live,
        phone_number_id="pnid-diagnose-pause",
        credentials_encrypted="{}",
        bot_enabled=True,
    )
    db.add(row)
    await db.commit()
    return row


async def _pause_ending(db, restaurant, *, ago: timedelta) -> None:
    """A conversation whose pause ENDED `ago` before now, and the message it ate.

    ⚠️ THE `ignored` DELIVERY IS PART OF THE FIXTURE, NOT SCENERY. The gate
    claims into `processed_messages` before it drops anything, so a real
    silenced message always leaves this row — and without one `_bot` reports
    "no inbound in 24h", which is a different fault with a different fix.
    """
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            bot_paused_until=datetime.now(UTC) - ago,
        )
    )
    db.add(
        ProcessedMessage(
            provider_message_id=f"wamid.TEST{ago.total_seconds()}",
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            status=MessageStatus.ignored,
        )
    )
    await db.commit()


async def test_a_pause_that_lapsed_seconds_ago_is_still_reported(
    db, restaurant, account, capsys
):
    """The incident, reproduced: the gate reopened just before anybody looked."""
    await _pause_ending(db, restaurant, ago=timedelta(seconds=12))

    await _bot()

    out = capsys.readouterr().out
    assert "0 active" in out, "the pause really has expired"
    assert "1 lapsed" in out
    # ⚠️ THE AGE, NOT JUST THE CLOCK TIME. A bare timestamp is a fact nobody
    # converts into "that covers the messages I am asking about".
    assert "ago)" in out
    assert "RECENTLY CLOSED" in out
    assert "by design" in out


async def test_it_does_not_blame_the_switch_when_the_switch_was_on(
    db, restaurant, account, capsys
):
    """The failure that cost this incident its diagnosis.

    Every gate is open, so there is no LIKELIEST CAUSE to print — and the old
    report stopped there, saying the fault must be outside the gates. It was
    not: it was a gate that had reopened.
    """
    await _pause_ending(db, restaurant, ago=timedelta(seconds=12))

    code = await _bot()

    out = capsys.readouterr().out
    assert code == 0, "nothing is closed right now"
    assert "LIKELIEST CAUSE" not in out
    assert "bot_enabled is False" not in out
    # The all-clear must not be the last word when a pause explains the silence.
    outside = out.index("fault is outside")
    assert out.index("RECENTLY CLOSED") > outside


async def test_an_old_pause_is_not_reported(db, restaurant, account, capsys):
    """A window, not a full history — yesterday's pause explains nothing today."""
    await _pause_ending(db, restaurant, ago=_LAPSED_WINDOW + timedelta(minutes=1))

    await _bot()

    out = capsys.readouterr().out
    assert "0 active, 0 lapsed" in out
    assert "RECENTLY CLOSED" not in out


async def test_an_active_pause_is_still_the_likeliest_cause(
    db, restaurant, account, capsys
):
    """The behaviour that already worked, guarded while the rest changed."""
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            bot_paused_until=datetime.now(UTC) + gate.PAUSE,
        )
    )
    await db.commit()

    code = await _bot()

    out = capsys.readouterr().out
    assert code == 1
    assert "1 active" in out
    assert "owner is replying by hand" in out
    assert "LIKELIEST CAUSE" in out
    assert "RECENTLY CLOSED" not in out, "it has not closed and reopened"


async def test_the_diner_number_is_masked(db, restaurant, account, capsys):
    """⚠️ A workflow log is readable by anyone who can dispatch one."""
    await _pause_ending(db, restaurant, ago=timedelta(seconds=12))

    await _bot()

    out = capsys.readouterr().out
    assert DINER not in out
    assert "••••0077" in out


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (timedelta(seconds=12), "12s"),
        (timedelta(minutes=10), "10m"),
        (timedelta(minutes=1, seconds=23), "1m23s"),
        (timedelta(hours=12), "12h"),
        (timedelta(hours=2, minutes=30), "2h30m"),
    ],
)
async def test_a_duration_never_renders_as_a_clock_time(value, expected):
    """⚠️ `str(timedelta(hours=12))` is `12:00:00`, three columns from a real
    timestamp in the same report."""
    assert _span(value) == expected
    assert ":" not in _span(value)
