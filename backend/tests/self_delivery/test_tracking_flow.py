"""The diner's tracker as a WhatsApp Flow, and the feedback that comes back.

⚠️ STATIC, NOT DATA-EXCHANGE, WHICH IS WHY THE LIVE PART IS A LINK. Flow JSON
has no map component, and every flow in this codebase is baked at send time with
nothing fetched while it is open (`app/chat/flow.py`). So "where is my rider" is
answered at `/t/<token>` in a browser, and the flow keeps what a flow is good
at: a summary to glance at and a form to fill in once.

⚠️ THE `flow_token` IS THE ORDER'S TRACKING TOKEN, AND THAT IS THE WHOLE ROUTING
DESIGN. `app/api/webhooks.py` tells the cart and customize flows apart by a
`kind` on the diner's SESSION — one slot, overwritten by the next cart. This
flow is sent on acceptance and answered whenever the diner gets round to it,
long after that slot has moved on. Reusing the tracking token means a submission
identifies its own order by a hash lookup with no session state involved.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.chat import tracking_flow as trackingmod
from app.models.notification import NotificationKind
from app.models.order import OrderStatus
from app.models.self_delivery import OrderFeedback
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount
from app.orders.service import OrderService
from tests.cart.conftest import other_restaurant  # noqa: F401
from app.self_delivery import tokens, tracking


class Recorder:
    """A channel that keeps what it was asked to send."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    @property
    def configured(self) -> bool:
        return True

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        return f"wamid.{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:  # pragma: no cover
        pass


@pytest.fixture
async def window_open(db):
    """A recorded inbound message — what opens Meta's 24-hour window.

    ⚠️ WITHOUT IT THE NOTIFIER SENDS NOTHING AND SAYS SO QUIETLY, marking the
    row `skipped_window`. That is correct behaviour and it makes every
    assertion below vacuous, so the window is opened explicitly rather than
    assumed. In production it is open by construction: acceptance happens
    minutes after the diner ordered.
    """
    from datetime import UTC, datetime, timedelta

    from app.models.messaging import MessageStatus, ProcessedMessage
    from tests.cart.conftest import DINER

    db.add(
        ProcessedMessage(
            provider_message_id="wamid.INTRACK",
            diner_wa_id=DINER,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(minutes=5),
        )
    )
    await db.commit()


@pytest.fixture
async def account(db, restaurant):
    row = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live,
        phone_number_id="1342343178954784",
        waba_id="1883338595976435",
        tracking_flow_id="9988776655",
        # ⚠️ **§231: THE TRACKER IS WHERE THIS FAILURE WAS FIRST FOUND.** Meta
        # encrypts the exchange with whatever key the SENDING NUMBER holds, and
        # `set_business_encryption`'s own comment records what happened when
        # none did: "every restaurant's number held nothing and every tracker
        # was undecryptable from the day it was provisioned". `offer` declines
        # without one now, so a row that is expected to SEND must hold it.
        flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ------------------------------------------------------------------ the JSON


def test_the_flow_has_a_summary_a_review_and_a_support_screen():
    screens = {screen["id"]: screen for screen in trackingmod.flow_json()["screens"]}

    assert set(screens) == {
        trackingmod.TRACK, trackingmod.REVIEW, trackingmod.SUPPORT,
    }
    # ⚠️ TWO TERMINAL SCREENS, which is the normal shape for a flow with two
    # different things to submit. A screen carrying a `complete` action IS an
    # endpoint, and REVIEW navigating onward to SUPPORT does not change that.
    assert screens[trackingmod.REVIEW]["terminal"] is True
    assert screens[trackingmod.SUPPORT]["terminal"] is True


def test_support_is_reachable_without_going_through_the_review():
    """⚠️ THE ORDER THAT NEVER ARRIVED IS THE ONE WORTH COMPLAINING ABOUT.

    The rating is gated on delivery — collected mid-cook it rates the wait.
    Support is not, so the tracking screen has its own way in rather than
    routing everybody through a form they cannot yet fill.
    """
    track = trackingmod.flow_json()["screens"][0]
    targets = [
        child["on-click-action"]["next"]["name"]
        for child in track["layout"]["children"]
        if child.get("on-click-action", {}).get("name") == "navigate"
    ]

    assert trackingmod.SUPPORT in targets
    assert trackingmod.REVIEW in targets


def test_the_live_position_is_a_link_out_and_not_a_screen():
    """⚠️ FLOW JSON HAS NO MAP COMPONENT, so pretending otherwise here would
    mean rendering somebody's rider as a sentence. The link goes where a map
    can be drawn."""
    track = trackingmod.flow_json()["screens"][0]
    children = track["layout"]["children"]

    link = next(c for c in children if c["type"] == "EmbeddedLink")
    assert link["on-click-action"]["name"] == "open_url"
    assert link["on-click-action"]["url"] == "${data.track_url}"


def test_no_conditional_operator_is_used_anywhere():
    """⚠️ META REJECTS A COMPARISON INSIDE `If` — "Expected single operand to be
    a boolean" — and this JSON can only be validated by uploading it, so an
    unproven construct is a deployment that fails at the last step.
    `app/chat/flow.py` records the whole lesson."""
    import json

    assert '"If"' not in json.dumps(trackingmod.flow_json())


def test_the_order_lines_are_one_block_because_flow_json_has_no_repeater():
    """A layout cannot repeat a component group over an array — `data-source`
    binds options within one component, never components themselves. There is
    no interaction here, only reading, so a joined block has no ceiling to fall
    off the way fixed slots do."""
    data = trackingmod.screen_data(
        code="ND4K2P9",
        status_label="being cooked now",
        lines=[f"{n}× Dish {n}" for n in range(1, 20)],
        total="₹838",
        track_url="https://example.test/t/abc",
    )

    assert data["summary"].count("\n") >= 19
    assert "Total ₹838" in data["summary"]


# ----------------------------------------------------------------- the send


@pytest.mark.parametrize("provider", [ChannelProvider.meta_cloud, ChannelProvider.gupshup])
async def test_accepting_an_order_sends_the_tracker_instead_of_plain_text(
    db, sessions, restaurant, account, window_open, make_order, provider,
):
    from app.messaging.notifier import Notifier

    account.provider = provider
    await db.commit()
    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    (payload,) = channel.sent
    assert payload["type"] == "interactive"
    assert payload["interactive"]["type"] == "flow"
    parameters = payload["interactive"]["action"]["parameters"]
    assert parameters["flow_id"] == account.tracking_flow_id
    # ⚠️ NO ACTION PAYLOAD. Meta rejects the key's presence alongside
    # `data_exchange`, so the first screen comes from the endpoint's INIT
    # reply — `tracking_flow.exchange` answers with TRACK. This assertion used
    # to read the payload, and passed, because nothing here talks to Meta.
    assert "flow_action_payload" not in parameters
    assert parameters["flow_action"] == "data_exchange"


async def test_the_link_in_the_flow_opens_this_order(
    db, sessions, restaurant, account, window_open, make_order
):
    """The token is minted inside the send, so this is the only check that the
    thing on the diner's phone actually resolves."""
    from app.messaging.notifier import Notifier

    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    parameters = channel.sent[0]["interactive"]["action"]["parameters"]
    token = parameters["flow_token"]

    await db.refresh(order)
    assert order.tracking_token_hash == tokens.fingerprint(token)
    assert (await tracking.resolve(db, token)).id == order.id


async def test_the_send_opens_the_flow_live_and_bakes_nothing(
    db, sessions, restaurant, account, window_open, make_order
):
    """⚠️ `data_exchange`, NOT `navigate`, AND NO BAKED SCREEN DATA.

    This is the whole reason the separate status messages could stop: the
    screen is read from the order at the moment somebody opens it, rather than
    frozen when the kitchen accepted. Sending baked data as well would render
    the stale copy first and replace it — a flicker, and a lie for the instant
    it is on screen.
    """
    from app.messaging.notifier import Notifier

    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()
    await Notifier(sessions, channel=channel).drain_once()

    parameters = channel.sent[0]["interactive"]["action"]["parameters"]

    assert parameters["flow_action"] == "data_exchange"
    assert "flow_action_payload" not in parameters


async def test_the_live_screen_reads_the_order_as_it_stands_now(
    db, sessions, restaurant, account, window_open, make_order
):
    """The property four separate messages used to provide, in one surface.

    The tracker is sent when the kitchen accepts. By the time a diner opens it
    the order has usually moved, and what they see is what is true then — not
    what was true at send.
    """
    from app.chat.flow_crypto import Request
    from app.messaging.notifier import Notifier

    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()
    await Notifier(sessions, channel=channel).drain_once()
    token = channel.sent[0]["interactive"]["action"]["parameters"]["flow_token"]

    # The order moves on, with no further message sent.
    for status in (OrderStatus.ready, OrderStatus.out_for_delivery):
        await OrderService(db).set_status(restaurant.id, order.code, status)

    opened = await trackingmod.exchange(
        db,
        Request(
            action="INIT", screen=None, data={}, flow_token=token,
            version="3.0", aes_key=b"", iv=b"",
        ),
    )

    assert opened["screen"] == trackingmod.TRACK
    assert "out for delivery" in opened["data"]["status"]
    assert opened["data"]["track_url"].endswith(f"/t/{token}")


async def test_an_unknown_token_gets_a_screen_rather_than_a_dead_end(db):
    """⚠️ META RENDERS AN ERROR RESPONSE AS A DEAD END WITH NO EXPLANATION. A
    screen can at least say what happened, and the realistic cause is a link
    from a very old message."""
    from app.chat.flow_crypto import Request

    answer = await trackingmod.exchange(
        db,
        Request(
            action="INIT", screen=None, data={}, flow_token="nope",
            version="3.0", aes_key=b"", iv=b"",
        ),
    )

    assert answer["screen"] == trackingmod.TRACK
    # Every key the screen binds, or it renders blank with no error anywhere.
    assert set(answer["data"]) == {"heading", "status", "summary", "track_url"}


async def test_a_tenant_with_no_tracker_flow_still_gets_plain_text(
    db, sessions, restaurant, account, window_open, make_order
):
    """⚠️ EVERY REASON TO FALL BACK IS A NORMAL STATE. A WABA where the flow was
    never provisioned must not mean a diner hears nothing."""
    from app.messaging.notifier import Notifier

    account.tracking_flow_id = None
    await db.commit()
    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    assert channel.sent[0]["type"] == "text"
    assert "cooking" in channel.sent[0]["text"]["body"]


async def test_the_intermediate_statuses_send_nothing_at_all(
    db, sessions, restaurant, account, window_open, make_order
):
    """⚠️ THE TRACKER REPLACED THESE MESSAGES, IT DOES NOT ACCOMPANY THEM.

    `ready` and `out_for_delivery` each used to arrive as their own text,
    because the tracker was baked at send time and could not show them. It reads
    the order on every open now, so those two said nothing a diner could not
    already see — three pings for one meal. Sending a second tracker instead
    would be a duplicate of a form they already have.
    """
    from app.messaging.notifier import Notifier

    order = await make_order(status=OrderStatus.preparing)
    for status in (OrderStatus.ready, OrderStatus.out_for_delivery):
        await OrderService(db).set_status(restaurant.id, order.code, status)
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    assert channel.sent == []


async def test_completion_hands_off_to_the_discovery_bot(
    db, sessions, restaurant, account, window_open, make_order, monkeypatch
):
    """⚠️ THE LAST MESSAGE OF AN ORDER IS THE ONLY ONE THAT POINTS ELSEWHERE.

    It does not announce the delivery — the diner is holding the food, and the
    tracker says so if they look. It is the one moment they are done with this
    restaurant and receptive to another, and it comes from the RESTAURANT'S own
    bot, which is the only reason it is allowed to exist at all.
    """
    from app.core.config import settings
    from app.messaging.notifier import Notifier

    monkeypatch.setattr(settings, "platform_display_number", "919000012345")

    order = await make_order(status=OrderStatus.out_for_delivery)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.completed
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    (payload,) = channel.sent
    body = payload["text"]["body"]
    assert payload["type"] == "text"
    assert "NOKVO Dine" in body
    assert "wa.me/919000012345" in body
    assert order.code in body


async def test_a_cancellation_still_reaches_them_without_opening_anything(
    db, sessions, restaurant, account, window_open, make_order
):
    """⚠️ A FLOW IS PULL, AND SOMEBODY WHOSE ORDER IS NOT COMING HAS NO REASON
    TO OPEN ONE. This is the product reaching out to say something the diner
    cannot otherwise learn — that their food is not coming, and that they have
    not been charged."""
    from app.messaging.notifier import Notifier

    order = await make_order(status=OrderStatus.preparing)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.cancelled
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    (payload,) = channel.sent
    assert payload["type"] == "text"
    assert "haven't been charged" in payload["text"]["body"]


async def test_only_one_message_goes_out_per_notification(
    db, sessions, restaurant, account, window_open, make_order
):
    """⚠️ THE FLOW REPLACES THE TEXT; IT DOES NOT ACCOMPANY IT. Two sends would
    leave the retry logic with two things to be idempotent about and one column
    to remember them in."""
    from app.messaging.notifier import Notifier
    from app.models.notification import Notification

    order = await make_order(status=OrderStatus.new)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    channel = Recorder()

    await Notifier(sessions, channel=channel).drain_once()

    assert len(channel.sent) == 1
    rows = (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.order_preparing
            )
        )
    ).scalars().all()
    assert len(rows) == 1


# --------------------------------------------------------------- coming back


async def test_a_rating_is_recorded_against_its_own_order(
    db, restaurant, account, make_order
):
    from app.api.webhooks import _tracking_feedback

    order = await make_order(status=OrderStatus.completed)
    token = tracking.mint_link(order)
    await db.commit()

    replies = await _tracking_feedback(
        db,
        restaurant,
        {"flow_token": token, "rating": "4", "comment": "  Lovely.  "},
    )

    assert replies and replies[0]["type"] == "text"
    stored = await tracking.feedback_for(db, order.id)
    assert (stored.rating, stored.comment) == (4, "Lovely.")


async def test_a_submission_that_is_not_a_tracker_is_left_alone(
    db, restaurant, account
):
    """`None` means "not mine", and lets the cart flows have it. A handler that
    claimed everything would swallow every cart submission on the platform."""
    from app.api.webhooks import _tracking_feedback

    assert await _tracking_feedback(
        db, restaurant, {"flow_token": "a-cart-flow-token"}
    ) is None


async def test_a_rating_before_the_food_arrives_is_declined_kindly(
    db, restaurant, account, make_order
):
    """⚠️ THE FLOW IS SENT ON ACCEPTANCE, so a diner genuinely CAN open it and
    rate the meal before it exists — and a rating collected mid-cook is a rating
    of the wait, which the restaurant cannot tell apart afterwards."""
    from app.api.webhooks import _tracking_feedback

    order = await make_order(status=OrderStatus.preparing)
    token = tracking.mint_link(order)
    await db.commit()

    replies = await _tracking_feedback(
        db, restaurant, {"flow_token": token, "rating": "5"}
    )

    assert replies and "once order" in replies[0]["text"]["body"]
    assert await tracking.feedback_for(db, order.id) is None


async def test_a_submission_for_another_restaurants_order_is_refused(
    db, restaurant, other_restaurant, account, make_order
):
    """A token that resolves to another tenant's order is not a routing
    question, it is a forged submission."""
    from app.api.webhooks import _tracking_feedback

    order = await make_order(status=OrderStatus.completed)
    token = tracking.mint_link(order)
    await db.commit()

    assert await _tracking_feedback(
        db, other_restaurant, {"flow_token": token, "rating": "5"}
    ) is None
    assert await tracking.feedback_for(db, order.id) is None


async def test_a_missing_rating_records_nothing(
    db, restaurant, account, make_order
):
    """`RadioButtonsGroup` is `required`, but a forged or malformed payload is
    not bound by that."""
    from app.api.webhooks import _tracking_feedback

    order = await make_order(status=OrderStatus.completed)
    token = tracking.mint_link(order)
    await db.commit()

    assert await _tracking_feedback(
        db, restaurant, {"flow_token": token, "comment": "no stars given"}
    ) == []
    assert await tracking.feedback_for(db, order.id) is None


async def test_answering_twice_corrects_rather_than_duplicates(
    db, restaurant, account, make_order
):
    from app.api.webhooks import _tracking_feedback

    order = await make_order(status=OrderStatus.completed)
    token = tracking.mint_link(order)
    await db.commit()

    await _tracking_feedback(db, restaurant, {"flow_token": token, "rating": "2"})
    await _tracking_feedback(db, restaurant, {"flow_token": token, "rating": "5"})

    rows = (
        await db.execute(
            select(OrderFeedback).where(OrderFeedback.order_id == order.id)
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].rating == 5
