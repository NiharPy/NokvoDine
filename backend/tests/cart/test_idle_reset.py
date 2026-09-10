"""A diner who walks away comes back to a fresh order, not a stale one.

The journey these guard is the one nothing noticed before: `await_address`
outlives the intent it was set for, so the next message — whenever it lands —
is read as a street address instead of as whatever it says.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api import webhooks
from app.cart.service import CartService
from app.chat import idle, navigation
from app.core.config import settings
from app.models.cart import Cart, CartStatus
from app.models.messaging import DinerSession, MessageStatus, ProcessedMessage
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat, send  # noqa: F401


@pytest.fixture
def pipeline(chat, monkeypatch):  # noqa: F811
    """`chat` fails on any LLM call; here reaching it is the whole point.

    A reset diner saying "hi" MUST arrive at the ordinary food pipeline. That
    is the assertion, so the pipeline has to be reachable and recorded rather
    than fatal.
    """
    seen = []

    async def record(payload, *args, **kwargs):
        seen.append(payload)
        return SimpleNamespace(
            reply="Sure — what would you like?", buttons=[],
            duplicate=False, intent="menu_question", effect=None,
        )

    monkeypatch.setattr(webhooks, "handle_message", record)
    return SimpleNamespace(seen=seen, recorder=chat.recorder, account=chat.account)


async def ghost(db, restaurant, minutes: int, *, stage="await_address"):
    """Put the diner mid-order and move their last message into the past."""
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = stage
    session.last_diner_message_at = datetime.now(UTC) - timedelta(minutes=minutes)
    await db.commit()
    return session


async def reread(db, restaurant):
    # `handle_inbound` commits on its own session; without `populate_existing`
    # the identity map answers from before the handler ran.
    return (
        await db.execute(
            select(DinerSession)
            .where(
                DinerSession.restaurant_id == restaurant.id,
                DinerSession.diner_wa_id == DINER,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def carts(db, restaurant):
    return (
        (
            await db.execute(
                select(Cart)
                .where(Cart.restaurant_id == restaurant.id, Cart.diner_wa_id == DINER)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )


async def test_a_ghosted_address_prompt_does_not_eat_the_next_message(
    pipeline, db, restaurant, menu
):
    """THE BUG. Two days later "hi" is a greeting, not a street address."""
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await ghost(db, restaurant, minutes=16)

    await send("hi", wamid="wamid.GHOST")

    # It reached the food pipeline, which is what "start from the beginning"
    # has to mean — not the address parser.
    assert [m.message for m in pipeline.seen] == ["hi"]
    session = await reread(db, restaurant)
    assert session.stage == "new"
    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.abandoned]

    # And they were told, by name, rather than finding an empty cart.
    notice = pipeline.recorder.sent[0]["text"]["body"]
    assert "2x Chicken Biryani" in notice
    assert "started fresh" in notice


async def test_fifteen_minutes_is_still_the_same_order(
    pipeline, db, restaurant, menu
):
    """The window is a boundary, not a suggestion — 14 minutes keeps the cart."""
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await ghost(db, restaurant, minutes=14)

    await send("Flat 402, Sai Residency", wamid="wamid.INSIDE")

    session = await reread(db, restaurant)
    assert session.stage == "await_address"
    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.active]
    assert pipeline.seen == []


async def test_a_null_stamp_with_no_ledger_evidence_is_not_idle(
    pipeline, db, restaurant, menu
):
    """⚠️ THE MIGRATION RISK. A null must start the clock, not end an order.

    Every row in the table has a null here on the day this ships. Reading that
    as "silent since the epoch" would abandon every live cart at once.
    """
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = "await_address"
    session.last_diner_message_at = None
    await db.commit()

    await send("Flat 402, Sai Residency", wamid="wamid.NULL")

    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.active]
    stored = await reread(db, restaurant)
    assert stored.stage == "await_address"
    # The clock started, so the NEXT silence is measurable.
    assert stored.last_diner_message_at is not None


async def test_every_message_restarts_the_clock(pipeline, db, restaurant, menu):
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await ghost(db, restaurant, minutes=14)

    await send("Flat 402, Sai Residency", wamid="wamid.TICK")
    first = (await reread(db, restaurant)).last_diner_message_at

    # Another 14 minutes from the FIRST message would be 28 from the original.
    # If the clock had not restarted, this second message would reset them.
    session = await navigation._session(db, restaurant.id, DINER)
    session.last_diner_message_at = first - timedelta(minutes=14)
    await db.commit()
    await send("Flat 402, Sai Residency", wamid="wamid.TICK2")

    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.active]


async def test_a_returning_diner_with_nothing_pending_is_told_nothing(
    pipeline, db, restaurant
):
    """Silence with no order is just a customer. Clear the memory, say nothing."""
    session = await ghost(db, restaurant, minutes=600, stage="new")
    session.last_referenced_menu_item_id = None
    session.last_operation = "add"
    await db.commit()

    await send("hi", wamid="wamid.RETURN")

    # The pipeline's own reply, and nothing about clearing an order they
    # never had.
    bodies = [m.get("text", {}).get("body", "") for m in pipeline.recorder.sent]
    assert not any("cleared" in b or "started fresh" in b for b in bodies)
    stored = await reread(db, restaurant)
    assert stored.last_operation is None  # stale memory still went


async def test_the_window_can_be_switched_off(pipeline, db, restaurant, menu, monkeypatch):
    monkeypatch.setattr(settings, "ordering_idle_reset_minutes", 0)
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await ghost(db, restaurant, minutes=6000)

    await send("Flat 402, Sai Residency", wamid="wamid.OFF")

    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.active]
    assert (await reread(db, restaurant)).stage == "await_address"


# --------------------------------------------------------------- unit checks


def _session(**kwargs):
    base = dict(
        stage="await_address", pending_flow=None, pending_quote=None,
        flow_v2_token=None, last_added_menu_item_id=None,
        last_referenced_menu_item_id=None, last_shown_menu_item_ids=[],
        last_operation=None, bot_paused_until=None,
        last_diner_message_at=datetime.now(UTC) - timedelta(minutes=30),
    )
    return SimpleNamespace(**{**base, **kwargs})


def _submission(token):
    return {
        "type": "interactive",
        "interactive": {
            "type": "nfm_reply",
            "nfm_reply": {"response_json": json.dumps({"flow_token": token})},
        },
    }


def test_a_live_v2_token_means_the_diner_was_working():
    session = _session(flow_v2_token="tok-v2")
    assert idle.still_working(session, _submission("tok-v2")) is True
    assert idle.still_working(session, _submission("tok-other")) is False


def test_a_live_slot_token_also_counts():
    """The address and customize forms hold their tokens in `pending_flow`."""
    session = _session(pending_flow={navigation.ADDRESS_SLOT: {"flow_token": "tok-a"}})
    assert idle.still_working(session, _submission("tok-a")) is True


def test_plain_text_is_never_working():
    assert idle.still_working(_session(), {"type": "text", "text": {"body": "hi"}}) is False


def test_forgetting_never_hands_a_paused_conversation_back():
    """⚠️ The owner's pause is the OWNER's, and the diner going quiet is not
    a reason to start talking over them."""
    paused = datetime.now(UTC) + timedelta(minutes=8)
    session = _session(bot_paused_until=paused, last_operation="add")
    idle._forget(session)
    assert session.bot_paused_until == paused
    assert session.last_operation is None


async def test_a_night_of_being_ignored_still_counts_as_silence(
    pipeline, db, restaurant, menu
):
    """⚠️ THE PRODUCTION BUG, 2026-09-10.

    The bot was switched off for twelve hours. The gate returns above the
    stamp, so every one of those messages left `last_diner_message_at` null —
    and reading null as "not idle" meant the diner came back to yesterday's
    cart and an `await_address` prompt they had long forgotten. The delivery
    ledger knew all along: the gate CLAIMS what it drops.
    """
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = "await_address"
    session.last_diner_message_at = None  # never stamped: the bot was off
    db.add(
        ProcessedMessage(
            provider_message_id="wamid.IGNORED",
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            status=MessageStatus.ignored,
            received_at=datetime.now(UTC) - timedelta(hours=12),
        )
    )
    await db.commit()

    await send("hi", wamid="wamid.MORNING")

    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.abandoned]
    assert (await reread(db, restaurant)).stage == "new"
    assert [m.message for m in pipeline.seen] == ["hi"]


async def test_the_ledger_only_answers_when_the_stamp_cannot(
    pipeline, db, restaurant, menu
):
    """A recent stamp wins over an ancient ledger row — no fallback query."""
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = "await_address"
    session.last_diner_message_at = datetime.now(UTC) - timedelta(minutes=2)
    db.add(
        ProcessedMessage(
            provider_message_id="wamid.ANCIENT",
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(days=3),
        )
    )
    await db.commit()

    await send("Flat 402, Sai Residency", wamid="wamid.RECENT")

    assert [c.status for c in await carts(db, restaurant)] == [CartStatus.active]
