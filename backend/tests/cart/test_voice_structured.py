"""A voice note carries a whole order AND its confirmation in one utterance.

⚠️ THIS IS THE ONE PLACE `decision.intents` IS CONTRACT RATHER THAN DIAGNOSTICS.
Everything below `CartPipeline.handle` still applies exactly one operation —
that invariant is the module's whole reason for existing and these tests must
not be read as loosening it. What changes for a transcribed message is that a
confirmation heard *alongside* the order is no longer thrown away.

The safety property pinned here is that a heard confirmation shows the CART and
never places an ORDER. `simple_confirmation` is the weakest intent in the
taxonomy (44.9% recall, `app/router/classifiers/llm.py:47`), so acting on it is
only defensible while the cost of a false positive is one look at your own cart.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api import webhooks
from app.api.diner import MessageOut
from app.cart import batch
from app.cart.pipeline import CartPipeline, Effect
from app.cart.service import CartService
from app.chat import render
from app.core.config import settings
from app.models.order import Order
from app.models.whatsapp import ChannelProvider
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Complexity, Intent
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat  # noqa: F401
from tests.channels.test_webhooks import envelope

pytestmark = pytest.mark.asyncio


def spoken(primary: Intent, *secondary: Intent) -> RoutingDecision:
    """What the router emits for one transcript: a primary and what rode along."""
    return RoutingDecision(
        intent=primary,
        model="mistral-small",
        confidence=0.95,
        complexity=Complexity.simple,
        intents=[primary, *secondary],
        language="en",
        source="llm",
    )


# --------------------------------------------------------------- the pipeline


async def test_a_spoken_confirmation_rides_along_with_the_order(db, restaurant):
    """"...and that's it, place the order" — an order AND a confirmation."""
    decision = spoken(Intent.multi_item_order, Intent.simple_confirmation)
    outcome = await CartPipeline(db).handle(
        decision, "two butter naans and a paneer tikka, that's it place the order",
        restaurant.id, DINER, voice=True,
    )
    assert outcome.then_checkout is True


async def test_a_bare_spoken_confirmation_is_enough(db, restaurant):
    """A voice note that says only "yes, go ahead" still reaches the cart."""
    outcome = await CartPipeline(db).handle(
        spoken(Intent.simple_confirmation), "yes go ahead", restaurant.id,
        DINER, voice=True,
    )
    assert outcome.then_checkout is True


async def test_typing_the_same_thing_ignores_the_secondary_intent(db, restaurant):
    """⚠️ THE TEXT PATH MUST NOT MOVE. One typed message, one operation."""
    decision = spoken(Intent.multi_item_order, Intent.simple_confirmation)
    outcome = await CartPipeline(db).handle(
        decision, "two butter naans and a paneer tikka, that's it place the order",
        restaurant.id, DINER,
    )
    assert outcome.then_checkout is False


async def test_a_voice_note_with_no_confirmation_does_not_invent_one(db, restaurant):
    outcome = await CartPipeline(db).handle(
        spoken(Intent.simple_cart_add), "add a butter naan", restaurant.id,
        DINER, voice=True,
    )
    assert outcome.then_checkout is False


# ------------------------------------------------------------------- batching


def test_voice_implies_batch_even_with_the_flag_off(monkeypatch, restaurant):
    """⚠️ THE SINGLE-ITEM FALLBACK DROPS ITEMS SILENTLY, WHICH IS THE BUG."""
    monkeypatch.setattr(settings, "ordering_batch_enabled", False)
    assert batch.enabled(restaurant.id) is False
    assert batch.enabled(restaurant.id, voice=True) is True


def test_voice_deliberately_bypasses_the_batch_switch(monkeypatch, restaurant):
    """⚠️ **THIS USED TO ASSERT THE OPPOSITE, AND THE GATE IT NAMED IS GONE.**

    It was `test_voice_does_not_escape_the_pilot_gate`: voice bypasses
    `ordering_batch_enabled` by design — a spoken order is parsed as a batch
    whether or not typed batching is on — and `ordering_pilot_restaurant_ids`
    was the backstop that still refused. §227 deleted that cohort, so the
    backstop is gone and the bypass is total.

    That is correct rather than alarming, because voice has a switch of its own
    and it is checked EARLIER: `app/messaging/inbox.py` refuses with
    `VoiceError("not_enabled")` unless `voice_ordering_enabled` is set, long
    before this function is reached. Reaching here with `voice=True` means that
    gate has already said yes.
    """
    monkeypatch.setattr(settings, "ordering_batch_enabled", False)

    assert batch.enabled(restaurant.id) is False, "typed batching stays off"
    assert batch.enabled(restaurant.id, voice=True) is True, (
        "a spoken order is a batch regardless; `voice_ordering_enabled` is its gate"
    )


def test_the_voice_switch_is_what_actually_refuses_a_spoken_order():
    """⚠️ NAMED HERE SO THE BYPASS ABOVE IS NOT READ AS 'NOTHING STOPS VOICE'.

    The refusal lives in the inbox, before any of this: a deployment with
    `voice_ordering_enabled` false raises `VoiceError("not_enabled")` on the
    audio branch and never transcribes anything.
    """
    import inspect

    from app.messaging import inbox

    source = inspect.getsource(inbox)
    assert "voice_ordering_enabled" in source
    assert 'VoiceError("not_enabled")' in source


# ---------------------------------------------------------------- the reply


async def send(text, *, wamid="wamid.VOICE"):
    body = envelope("flow-phone", text, wamid)
    body["entry"][0]["changes"][0]["value"]["messages"][0]["from"] = DINER
    await webhooks.handle_inbound(body, ChannelProvider.gupshup)


@pytest.fixture
def confirming(monkeypatch):
    """The pipeline, stubbed to report that a confirmation was heard."""
    async def handle_message(body, db, engine):
        return MessageOut(
            effect=Effect.no_mutation, intent="simple_confirmation",
            model="mistral-small", confidence=0.95, then_checkout=True,
        )
    monkeypatch.setattr(webhooks, "handle_message", handle_message)


async def test_a_heard_confirmation_shows_the_cart_and_places_nothing(
    chat, confirming, db, restaurant, menu,
):
    """⚠️ THE CART, NOT THE ORDER. The tap is what opens the flow, not the voice."""
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)

    await send("two butter naans, that's it, place the order")

    first = chat.recorder.sent[0]
    assert first["interactive"]["type"] == "button"
    assert "Your order" in first["interactive"]["body"]["text"]
    # The diner still has to press it — that is the whole safety argument.
    buttons = first["interactive"]["action"]["buttons"]
    assert any(b["reply"]["id"] == render.CHECKOUT for b in buttons)
    # Nothing was placed, and no flow was opened by the voice note itself.
    assert (await db.execute(select(Order))).scalars().all() == []
    assert not any(
        sent.get("interactive", {}).get("type") == "flow"
        for sent in chat.recorder.sent
    )


async def test_a_confirmation_on_an_empty_cart_offers_no_place_order(
    chat, confirming, db, restaurant, menu,
):
    """Mishearing "yes" with nothing in the cart must not offer checkout."""
    await send("yes go ahead")

    first = chat.recorder.sent[0]
    buttons = first.get("interactive", {}).get("action", {}).get("buttons", [])
    assert not any(b["reply"]["id"] == render.CHECKOUT for b in buttons)
    assert (await db.execute(select(Order))).scalars().all() == []
