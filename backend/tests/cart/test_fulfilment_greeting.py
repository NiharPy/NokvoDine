"""The greeting asks how the food is handed over, and the answer sticks.

§169 put "Deliver to me" / "I'll collect" on the CART, and argued it was the
only place it could be asked: a fork after `CHECKOUT` is one the checkout Flows
walk straight past. §170 asks it EARLIER instead — on the greeting, which is a
message that was going out anyway — so the bill is right the first time the
diner sees it rather than re-pricing itself at the end.

⚠️ **WHAT THESE PIN IS THAT ASKING TWICE IS A BUG.** A diner who taps
"Takeaway" on the welcome and is then asked "delivery or collection?" again on
their cart has been told their tap did not register, which is worse than never
having been asked early at all.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.chat import render
from app.chat.navigation import CartNavigation, addition_summary, greeting, welcome
from app.models.order import FulfilmentMode
from app.models.restaurant import FulfilmentModes

pytestmark = pytest.mark.asyncio

DINER = "919000000078"


def _titles(payload: dict) -> list[str]:
    return [
        b["reply"]["title"] for b in payload["interactive"]["action"]["buttons"]
    ]


def _ids(payload: dict) -> list[str]:
    return [b["reply"]["id"] for b in payload["interactive"]["action"]["buttons"]]


async def _both(db, restaurant):
    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    return restaurant


# ------------------------------------------------------------- the question


async def test_a_kitchen_offering_both_asks_on_the_welcome(db, restaurant, menu):
    """The feature. Two buttons, on the message that was being sent anyway."""
    await _both(db, restaurant)

    replies = await welcome(db, restaurant, DINER)

    assert _titles(replies[0]) == ["Delivery", "Takeaway"]
    assert _ids(replies[0]) == ["mode:delivery", "mode:takeaway"]


async def test_the_question_goes_out_alone(db, restaurant, menu):
    """⚠️ **THIS ASSERTED THE OPPOSITE UNTIL README §183, AND THE ARGUMENT IT
    MADE WAS SOUND WHEN IT WAS WRITTEN.** §170 sent the category list with the
    buttons so that withholding it could not "reintroduce exactly the cost §169
    removed" — a diner who ignores both buttons should be where they always
    were.

    What changed is that answering now DOES something: `_choose_mode` hands
    back the menu the moment either button is tapped, so ignoring them costs one
    tap rather than a turn, and a diner who types "two biryanis" still reaches
    the cart because the classifier never needed the list on screen.

    What it cost was worse. Two interactive messages arrived together, WhatsApp
    gives no clue which to engage, and the same list was sent again one tap
    later — the bot repeating itself inside two taps.
    """
    await _both(db, restaurant)

    replies = await welcome(db, restaurant, DINER)

    assert len(replies) == 1
    assert _titles(replies[0]) == ["Delivery", "Takeaway"]


async def test_a_kitchen_that_asks_nothing_still_gets_its_menu(
    db, restaurant, menu
):
    """⚠️ **THE HALF §183 MUST NOT TAKE WITH IT.** Suppressing the list
    unconditionally would leave a `delivery_only` kitchen's greeting with no
    buttons AND no menu — a dead end for every diner at a restaurant that never
    asked anything. The list goes only where a question replaces it."""
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    replies = await welcome(db, restaurant, DINER)

    assert len(replies) == 2
    assert replies[1]["interactive"]["type"] == "list"


async def test_a_delivery_only_kitchen_is_greeted_exactly_as_before(
    db, restaurant, menu
):
    """⚠️ THE COMPATIBILITY ASSERTION, AND IT PINS THE MODE SINCE §179.
    `delivery_only` used to be what every restaurant was until somebody ran
    `app.fulfilment set`, so this test leaned on the fixture default. The
    default is now `both`, and a test ABOUT delivery_only that gets its subject
    from a default is a test that silently changes subject the day the default
    moves — which is exactly what it did. This is still the greeting every
    kitchen that does not do collection gets: plain text, no buttons."""
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    replies = await welcome(db, restaurant, DINER)

    assert replies[0]["type"] == "text"
    assert "collecting" not in replies[0]["text"]["body"]


async def test_a_takeaway_only_kitchen_is_not_asked_either(db, restaurant, menu):
    """One mode is not a choice. `FulfilmentModes.asks()` is the only gate."""
    restaurant.fulfilment_modes = FulfilmentModes.takeaway_only
    await db.commit()

    replies = await welcome(db, restaurant, DINER)

    assert replies[0]["type"] == "text"


async def test_a_greeting_writes_no_cart(db, restaurant, menu):
    """⚠️ READ, NOT CREATED. Saying hello must not leave a row behind — the
    question is asked BECAUSE there is no answer, and "no cart" is no answer."""
    from app.cart.service import CartService

    await _both(db, restaurant)

    await welcome(db, restaurant, DINER)

    assert await CartService(db).get_cart(restaurant.id, DINER) is None


async def test_the_question_stops_being_asked_once_it_is_answered(
    db, restaurant, menu
):
    """A diner who says hi twice is not asked twice."""
    await _both(db, restaurant)
    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")

    replies = await welcome(db, restaurant, DINER)

    assert replies[0]["type"] == "text", "the answer is in; nothing to ask"


# --------------------------------------------------------------- the answer


async def test_answering_prices_the_cart_before_the_first_dish(
    db, restaurant, menu
):
    """⚠️ **THE WHOLE POINT OF ASKING EARLY.** The mode decides the delivery
    line, and `calculate_totals` reads it off the cart — so answering before
    anything is added means the first cart the diner ever sees is already
    correct, rather than quoting ₹10/km at somebody who is walking over."""
    from app.cart.service import CartService

    await _both(db, restaurant)

    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    totals = await svc.calculate_totals(
        await svc.get_cart(restaurant.id, DINER), restaurant.id
    )

    assert totals.takeaway
    assert totals.delivery_per_km_paise is None
    assert not totals.unpriced_delivery


async def test_answering_places_nothing(db, restaurant, menu):
    """⚠️ `mode:takeaway` IS NOT `takeaway`. One is an answer about a cart, the
    other is "place this order for collection". A diner who taps a button on the
    welcome message has not ordered anything — there is nothing to order yet."""
    from sqlalchemy import select

    from app.models.order import Order

    await _both(db, restaurant)

    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")

    orders = (await db.execute(select(Order))).scalars().all()
    assert orders == []


@pytest.mark.parametrize(
    ("tap", "confirmation"),
    [("mode:takeaway", "Collection it is"), ("mode:delivery", "Delivery it is")],
)
async def test_answering_hands_back_a_menu_to_order_from(
    db, restaurant, menu, tap, confirmation
):
    """A tap with no visible effect reads as a dropped tap. The confirmation
    says which button landed; the list beside it is the way on.

    ⚠️ BOTH BUTTONS, AND THE SECOND ONE WAS NOT COVERED. This asserted
    `mode:takeaway` alone, so half the greeting's question — the half most
    diners tap — had no test saying a menu comes back at all. The two share
    `_choose_mode` today, which is exactly why a regression in it would have
    been caught on one path and shipped on the other.
    """
    await _both(db, restaurant)

    replies = await CartNavigation(db).handle(restaurant, DINER, tap)

    assert confirmation in replies[0]["text"]["body"]
    assert replies[1]["interactive"]["type"] == "list"


@pytest.mark.parametrize("tap", ["mode:takeaway", "mode:delivery"])
async def test_a_menu_follows_the_answer_even_when_a_cart_is_already_open(
    db, restaurant, menu, tap
):
    """⚠️ THE OTHER HALF OF "AND THEN WHAT", AND IT TAKES A DIFFERENT BRANCH.

    `_choose_mode` answers an EMPTY cart with the menu and a cart with lines in
    it with the cart — repriced, because the delivery line has just changed.
    Two branches, and only the first was tested, so "the menu list appears
    after either button" rested on the branch a returning diner does not take.

    It holds on both, because `summary` carries its own list ("Anything else?
    Tap a dish to add it."). That is the property worth pinning: whichever
    button, whatever the cart, the diner is left with something to order from
    rather than a confirmation and a dead end.
    """
    from app.cart.service import CartService

    await _both(db, restaurant)
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )

    replies = await CartNavigation(db).handle(restaurant, DINER, tap)

    assert any(
        r.get("type") == "interactive"
        and r["interactive"].get("type") == "list"
        for r in replies
    ), "answering left the diner with no way to order"


async def test_an_unknown_mode_is_ignored_rather_than_raising(
    db, restaurant, menu
):
    """A reply id is diner-supplied by the time it returns through the webhook.
    `mode:dine_in` is a button this build never minted, and the answer to it is
    the cart — not a 500 and not an apology."""
    await _both(db, restaurant)

    replies = await CartNavigation(db).handle(restaurant, DINER, "mode:dine_in")

    assert replies, "an unrecognised mode still answers with something"


async def test_a_mode_the_kitchen_does_not_offer_is_refused(db, restaurant, menu):
    """⚠️ CHECKED EVEN THOUGH WE MINTED THE BUTTON. A `mode:delivery` tap can
    arrive from a message still sitting in the chat after the kitchen switched
    to collection only — taking it would put "Place order" on a cart whose
    delivery nobody is going to do."""
    from app.cart.service import CartService

    restaurant.fulfilment_modes = FulfilmentModes.takeaway_only
    await db.commit()
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    await CartNavigation(db).handle(restaurant, DINER, "mode:delivery")

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is FulfilmentMode.delivery, "unchanged"
    assert not cart.fulfilment_chosen, "nothing was recorded"


# ------------------------------------------------- and then the cart agrees


async def test_the_cart_confirms_the_choice_instead_of_re_asking(
    db, restaurant, menu
):
    """⚠️ **THE REGRESSION THIS FILE EXISTS FOR.** Two mode buttons on the cart
    of a diner who answered on the welcome reads as "your tap did not
    register" — and the bill above them is already priced their way."""
    from app.cart.service import CartService

    await _both(db, restaurant)
    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )

    replies = await CartNavigation(db).summary(restaurant.id, DINER)

    assert _titles(replies[0]) == [
        "Place order", "Deliver instead", "Refresh order"
    ]
    assert _ids(replies[0])[0] == render.TAKEAWAY, "collection places directly"


async def test_the_delivery_half_reads_the_same_way(db, restaurant, menu):
    """The other answer, and the one whose "Place order" opens a checkout."""
    from app.cart.service import CartService

    await _both(db, restaurant)
    await CartNavigation(db).handle(restaurant, DINER, "mode:delivery")
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )

    replies = await CartNavigation(db).summary(restaurant.id, DINER)

    assert _titles(replies[0]) == [
        "Place order", "Collect instead", "Refresh order"
    ]
    assert _ids(replies[0])[0] == render.CHECKOUT
    assert len(_titles(replies[0])) <= 3, "WhatsApp allows at most three"


async def test_a_cart_nobody_answered_for_still_asks(db, restaurant, menu):
    """⚠️ THE OTHER HALF OF THE COMPATIBILITY STORY, and why `fulfilment_chosen`
    is a column rather than a guess. A diner who ignored the welcome and typed
    "two biryanis" gets §169's cart exactly as it was — the mode on their cart
    reads `delivery` because that is the server default, not because anybody
    chose it."""
    from app.cart.service import CartService

    await _both(db, restaurant)
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )

    replies = await CartNavigation(db).summary(restaurant.id, DINER)

    assert _titles(replies[0]) == ["Deliver to me", "I'll collect", "Refresh order"]


async def test_switching_on_the_cart_reprices_and_places_nothing(
    db, restaurant, menu
):
    """⚠️ A CHOICE MADE WHILE BROWSING MUST BE UNDOABLE WITHOUT EMPTYING THE
    CART — §108's argument for an Undo over a confirmation, applied to a
    question asked three taps earlier. The switch changes the bill; it does not
    place an order."""
    from sqlalchemy import select

    from app.cart.service import CartService
    from app.models.order import Order

    await _both(db, restaurant)
    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    replies = await CartNavigation(db).handle(restaurant, DINER, "mode:delivery")

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is FulfilmentMode.delivery
    assert (await db.execute(select(Order))).scalars().all() == []
    assert "Collect from the restaurant" not in str(replies[0])
    assert _titles(replies[0])[0] == "Place order", "the cart came back"


async def test_the_menu_beside_the_cart_asks_the_same_question(
    db, restaurant, menu
):
    """⚠️ ONE WAY THE CART IS SHOWN, WHICH IS WHY THIS PASSES.
    `addition_summary` built the cart-plus-menu pair by hand, so it was a second
    renderer of the same message — and it would have re-asked a diner who had
    already answered, one message after `summary` stopped doing so."""
    from app.cart.service import CartService

    await _both(db, restaurant)
    await CartNavigation(db).handle(restaurant, DINER, "mode:takeaway")
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )

    replies = await addition_summary(db, restaurant, DINER)

    assert _titles(replies[0]) == [
        "Place order", "Deliver instead", "Refresh order"
    ]


# --------------------------------------------------------- the whole greeting


async def test_the_add_items_flow_no_longer_swallows_the_greeting(
    db, restaurant, menu, monkeypatch
):
    """⚠️ IT RETURNED THE FLOW AND NOTHING ELSE. A restaurant in the batch pilot
    greeted nobody — and after §170 would never have been asked how the food is
    handed over either, because the message carrying that question is the one
    the Flow displaced."""
    from app.chat import menu_picker

    calls: list[int] = []

    async def _offer(db, restaurant, diner, page=0):
        calls.append(1)
        return [{"type": "interactive", "interactive": {"type": "flow"}}]

    monkeypatch.setattr(menu_picker, "offer", _offer)

    # ---- a kitchen that asks: the question, and nothing else (§183)
    await _both(db, restaurant)
    asked = await greeting(db, restaurant, DINER)

    assert _titles(asked[0]) == ["Delivery", "Takeaway"], "still greeted"
    assert len(asked) == 1, "the menu follows the answer"
    # ⚠️ **`offer` IS NOT CALLED, NOT MERELY DISCARDED.** It MINTS A FLOW TOKEN
    # and commits it to the session, so calling it and dropping the result
    # would leave a token for a Flow nobody was sent, waiting for a submission
    # that can never arrive.
    assert calls == [], "no token minted for a Flow we did not send"

    # ---- a kitchen that asks nothing: the greeting AND the Flow, which is the
    # original bug this test exists for — the Flow used to return alone and a
    # restaurant in the batch pilot greeted nobody.
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()
    plain = await greeting(db, restaurant, DINER)

    assert plain[0]["type"] == "text"
    assert "Welcome to" in plain[0]["text"]["body"]
    assert plain[-1]["interactive"]["type"] == "flow"
    assert calls == [1]


# --------------------------------------------- through the real inbound handler
#
# ⚠️ EVERYTHING ABOVE DRIVES `CartNavigation` DIRECTLY, WHICH CANNOT PROVE THE
# BUTTON IS WIRED. `mode:takeaway` is a NEW reply-id grammar, and the webhook
# routes taps by `render.is_cart_action` before the router ever sees them — a
# new head left out of `_CART_ACTIONS` would reach the classifier as the word
# "Takeaway" and be answered as though it were a question about food. The same
# argument `tests/catalog/test_webhook_order.py` makes for its own envelope.

PNID = "pnid-fulfilment"


class _Recorder:
    """A channel that records instead of sending."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        return f"wamid.OUT{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:
        return None


def _envelope(button_id: str, title: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "waba-1", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"phone_number_id": PNID},
            "contacts": [{"wa_id": DINER}],
            "messages": [{
                "id": f"wamid.{button_id}",
                "from": DINER,
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": button_id, "title": title},
                },
            }],
        }}]}],
    }


@pytest.fixture
def channel(monkeypatch, sessions):
    from app.api import webhooks

    recorder = _Recorder()
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    async def _provider_for(db, restaurant_id):
        return recorder

    monkeypatch.setattr(webhooks.registry, "provider_for", _provider_for)
    return recorder


@pytest.fixture
async def connected(db, restaurant):
    from app.models.whatsapp import (
        ChannelProvider,
        ConnectionStatus,
        WhatsAppAccount,
    )

    account = WhatsAppAccount(
        restaurant_id=restaurant.id,
        # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.** Meta
        # encrypts the exchange with whatever key the SENDING NUMBER holds, so
        # `offer` declines when there is none rather than sending a form nobody
        # can open. A row created without this column has none.
        flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
        provider=ChannelProvider.gupshup,
        status=ConnectionStatus.live,
        phone_number_id=PNID,
        provider_app_id="gs-1",
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return account


async def test_the_button_is_routed_before_the_router(
    db, restaurant, menu, connected, channel
):
    """The tap reaches `CartNavigation`, not the classifier — and the diner gets
    an answer rather than a sentence about biryani."""
    from app.api import webhooks
    from app.cart.service import CartService
    from app.models.whatsapp import ChannelProvider

    await _both(db, restaurant)

    await webhooks.handle_inbound(
        _envelope("mode:takeaway", "Takeaway"), ChannelProvider.gupshup
    )

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart is not None and cart.fulfilment_chosen
    assert cart.fulfilment_mode is FulfilmentMode.takeaway
    assert channel.sent, "the tap was answered"
    assert "Collection it is" in channel.sent[0]["text"]["body"]


# ------------------------------------------- a question nobody was asked
#
# ⚠️ **FOUND IN PRODUCTION, THE FIRST TIME A REAL RESTAURANT WAS SWITCHED TO
# `both`.** The greeting asked nothing, and the reason was not the switch: a
# `delivery_only` cart shows a single "Place order", `_checkout` recorded that
# tap as an ANSWER to the mode question, and the greeting reads that flag to
# decide whether to ask. Every diner holding an open cart on the day collection
# was turned on was silently excluded from the question for the life of it.


async def test_placing_an_order_where_there_was_no_choice_answers_nothing(
    db, restaurant, menu
):
    """The bug. `delivery_only` offers one button, so tapping it is a checkout
    and not a decision about fulfilment. Pinned since §179 moved the default."""
    from app.cart.service import CartService

    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    await CartNavigation(db)._checkout(restaurant, DINER)

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is FulfilmentMode.delivery, "the bill is priced"
    assert not cart.fulfilment_chosen, "but nobody was asked anything"


async def test_the_question_survives_a_kitchen_turning_collection_on(
    db, restaurant, menu
):
    """⚠️ THE CONSEQUENCE, WHICH IS THE PART THAT WAS ACTUALLY REPORTED. A diner
    mid-cart when the kitchen switches to `both` must still be asked."""
    from app.cart.service import CartService
    from app.models.restaurant import FulfilmentModes

    # The kitchen has to START without the choice for "turning it on" to mean
    # anything. Pinned since §179 made `both` the default.
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1
    )
    await CartNavigation(db)._checkout(restaurant, DINER)

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()

    replies = await welcome(db, restaurant, DINER)

    assert _titles(replies[0]) == ["Delivery", "Takeaway"]


async def test_a_real_answer_is_still_recorded(db, restaurant, menu):
    """The other half — the gate must not swallow a genuine choice. Where the
    kitchen DOES offer both, tapping a cart button is an answer."""
    from app.cart.service import CartService

    await _both(db, restaurant)
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    await CartNavigation(db)._checkout(restaurant, DINER)

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.fulfilment_chosen
    assert cart.fulfilment_mode is FulfilmentMode.delivery


async def test_collecting_at_a_takeaway_only_kitchen_answers_nothing(
    db, restaurant, menu
):
    """The same rule on the other side. `takeaway_only` also shows one button."""
    from app.cart.service import CartService
    from app.models.restaurant import FulfilmentModes

    from app.models.cart import Cart

    restaurant.fulfilment_modes = FulfilmentModes.takeaway_only
    await db.commit()
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    cart_id = (await svc.get_cart(restaurant.id, DINER)).id

    await CartNavigation(db)._collect(restaurant, DINER)

    # ⚠️ BY ID, NOT `get_cart`. Collecting PLACES the order, which closes the
    # cart — `get_cart` only ever returns an active one, so it answers None
    # here and an assertion through it would pass for the wrong reason.
    cart = await db.get(Cart, cart_id)
    assert cart.fulfilment_mode is FulfilmentMode.takeaway, "the bill is priced"
    assert not cart.fulfilment_chosen, "but nobody was asked anything"
