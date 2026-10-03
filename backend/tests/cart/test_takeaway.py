"""Takeaway: the bill, and the two ways it was going to go wrong.

⚠️ BOTH FAILURES THESE PIN WERE FOUND BY READING, NOT BY A RED TEST, and neither
would have raised anything. A takeaway cart would have quoted a per-kilometre
delivery rate and then refused to name its own total on the pay button — a
worse product, silently, on every collection order. The regression is the point.
"""

from __future__ import annotations

import pytest

from app.cart.service import (
    DELIVERY_PLATFORM_FEE_PAISE,
    TAKEAWAY_PLATFORM_FEE_PAISE,
    CartService,
)
from app.chat import order_flow_v2 as v2
from app.chat import render
from app.models.order import FulfilmentMode

pytestmark = pytest.mark.asyncio

DINER = "919000000077"


async def _cart(db, restaurant, menu, *, takeaway: bool):
    """A one-dish cart in one mode or the other."""
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    cart = await svc.get_cart(restaurant.id, DINER)
    if takeaway:
        cart.fulfilment_mode = FulfilmentMode.takeaway
        await db.commit()
        cart = await svc.get_cart(restaurant.id, DINER)
    return svc, cart


# ----------------------------------------------------------------- the money


async def test_a_takeaway_cart_is_charged_no_delivery(db, restaurant, menu):
    """The whole feature, in one assertion: the total is the food, the tax and
    NOKVO's collection fee. Nothing else."""
    svc, cart = await _cart(db, restaurant, menu, takeaway=True)

    totals = await svc.calculate_totals(cart, restaurant.id)

    assert totals.delivery_paise == 0
    assert totals.takeaway
    assert totals.total_paise == (
        totals.subtotal_paise + totals.tax_paise + TAKEAWAY_PLATFORM_FEE_PAISE
    )


async def test_only_delivery_and_the_fee_differ_between_the_modes(
    db, restaurant, menu
):
    """⚠️ TAKEAWAY IS STILL NOT A DISCOUNT ON THE FOOD. Two lines may differ —
    delivery, and NOKVO's own fee since §187 — and nothing else may.

    ⚠️ **THE FOOD AND THE TAX ARE WHAT THIS PINS, AND THEY ARE THE HALF THAT
    DID NOT CHANGE.** The fee assertion was `takeaway == delivery` until §187
    priced a collection at ₹5, so the obvious edit was to drop the line. Dropped,
    this test would pass just as well if somebody zeroed the fee, or the tax, or
    quietly took 10% off a collection's subtotal — which is why both figures are
    named here rather than compared to each other.
    """
    svc, cart = await _cart(db, restaurant, menu, takeaway=False)
    delivery = await svc.calculate_totals(cart, restaurant.id)

    cart.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()
    takeaway = await svc.calculate_totals(
        await svc.get_cart(restaurant.id, DINER), restaurant.id
    )

    assert takeaway.subtotal_paise == delivery.subtotal_paise
    assert takeaway.tax_paise == delivery.tax_paise
    assert delivery.service_paise == DELIVERY_PLATFORM_FEE_PAISE == 750
    assert takeaway.service_paise == TAKEAWAY_PLATFORM_FEE_PAISE == 500
    # The gap is NOKVO's to give up, not the restaurant's: the kitchen's share
    # is `total − service` in both modes, so a cheaper fee is a cheaper bill for
    # the diner and an identical payout for the food.
    assert delivery.service_paise - takeaway.service_paise == 250


# ------------------------------------------------- landmine 1: unpriced_delivery


async def test_a_takeaway_cart_is_not_reported_as_unpriced(db, restaurant, menu):
    """⚠️ **THE REGRESSION THIS FILE EXISTS FOR.**

    `unpriced_delivery` is `delivery_per_km_paise is not None and delivery_km
    is None` — true of a takeaway cart at any kitchen with a rate configured,
    which since README §145/§146 is every kitchen. Left alone, every renderer
    would print "Delivery ₹10/km — added once you share your address" on an
    order nobody is delivering.

    It is fixed at the SOURCE: `calculate_totals` leaves the rate `None` for a
    collection, exactly as it already does for an empty cart. So this asserts
    the rate is absent, not that some renderer remembered to check a flag.
    """
    svc, cart = await _cart(db, restaurant, menu, takeaway=True)

    totals = await svc.calculate_totals(cart, restaurant.id)

    assert totals.delivery_per_km_paise is None
    assert totals.delivery_km is None
    assert not totals.unpriced_delivery


async def test_a_delivery_cart_still_quotes_the_rate(db, restaurant, menu):
    """The other half, and the one that stops the fix going too far. A cart
    with no address on a per-km kitchen MUST still say so."""
    svc, cart = await _cart(db, restaurant, menu, takeaway=False)

    totals = await svc.calculate_totals(cart, restaurant.id)

    assert totals.delivery_per_km_paise == 1000
    assert totals.unpriced_delivery
    assert not totals.takeaway


async def test_no_renderer_offers_a_takeaway_diner_a_delivery_rate(
    db, restaurant, menu
):
    """The three surfaces that branch on `unpriced_delivery`, checked together
    because they are three copies of one decision."""
    svc, cart = await _cart(db, restaurant, menu, takeaway=True)
    totals = await svc.calculate_totals(cart, restaurant.id)

    # Same shape `tests/cart/test_delivery_wording.py` builds — `cart_summary`
    # returns early on an empty list, so a real line is what exercises it.
    rows = [
        type(
            "Line",
            (),
            {
                "name": "Chicken Biryani",
                "quantity": item.quantity,
                "line_total_paise": item.line_total_paise,
                "cart_item_id": item.id,
                "customizations": {},
            },
        )()
        for item in cart.items
    ]
    body = render.cart_summary(rows, totals)["interactive"]["body"]["text"]
    assert "/km" not in body
    assert "Collect from the restaurant" in body

    lines = v2.money_lines(totals, paying=True, exact=True)
    assert lines["delivery_line"] == "Collect from the restaurant"
    assert "/km" not in lines["delivery_line"]


# ------------------------------------------------------- landmine 2: settled()


async def test_a_takeaway_total_is_settled_and_names_itself(db, restaurant, menu):
    """⚠️ A COLLECTION TOTAL IS EXACT, AND THE BUTTON SHOULD SAY SO.

    `settled()` answers False for every self-delivering kitchen, because a
    per-kilometre fee needs an address. No address is coming for a takeaway
    order, so nothing can move the number — and a screen that says
    "(estimated)" over a figure that cannot change is worse for no reason.
    """
    svc, cart = await _cart(db, restaurant, menu, takeaway=True)
    totals = await svc.calculate_totals(cart, restaurant.id)

    assert await v2.settled(db, restaurant, totals=totals) is True

    lines = v2.money_lines(totals, paying=True, exact=True)
    assert lines["pay_label"].startswith("Pay ")
    assert "(estimated)" not in lines["total_line"]


async def test_the_same_kitchen_is_unsettled_for_a_delivery(db, restaurant, menu):
    """⚠️ THE MODE, NOT THE RESTAURANT. The same kitchen answers both ways
    within a minute, which is why `settled` takes the totals rather than
    reading a column off the restaurant."""
    svc, cart = await _cart(db, restaurant, menu, takeaway=False)
    totals = await svc.calculate_totals(cart, restaurant.id)

    assert await v2.settled(db, restaurant, totals=totals) is False
    # And with no totals in hand it is still the restaurant's question.
    assert await v2.settled(db, restaurant) is False


# ------------------------------------------------------- choosing it, in chat


async def test_a_delivery_only_kitchen_offers_no_choice(db, restaurant, menu):
    """⚠️ THE COMPATIBILITY ASSERTION, NO LONGER THE DEFAULT. Until §179 every
    restaurant was `delivery_only` until somebody changed it and this test read
    that from the fixture; the default is now `both`, so the subject is set
    here. This is what a kitchen that does not do collection must keep seeing:
    one button, worded exactly as before."""
    from app.chat.navigation import CartNavigation
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    svc, _ = await _cart(db, restaurant, menu, takeaway=False)
    replies = await CartNavigation(db).summary(restaurant.id, DINER)

    titles = [b["reply"]["title"] for b in
              replies[0]["interactive"]["action"]["buttons"]]
    assert titles == ["Place order", "Refresh order"]


async def test_a_kitchen_offering_both_asks_on_the_cart(db, restaurant, menu):
    """Two buttons instead of one, in the message that was being sent anyway."""
    from app.chat.navigation import CartNavigation
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    await _cart(db, restaurant, menu, takeaway=False)

    replies = await CartNavigation(db).summary(restaurant.id, DINER)
    titles = [b["reply"]["title"] for b in
              replies[0]["interactive"]["action"]["buttons"]]

    assert titles == ["Deliver to me", "I'll collect", "Refresh order"]
    assert len(titles) <= 3, "WhatsApp allows at most three reply buttons"


async def test_collecting_places_the_order_without_asking_for_an_address(
    db, restaurant, menu
):
    """⚠️ NO ADDRESS PROMPT AND NO `ADDRESS_STAGE`. A diner who has just said
    they are collecting must not be asked where to send it, and must not have
    their next ordinary message swallowed as an address."""
    from app.chat import render
    from app.chat.navigation import ADDRESS_STAGE, CartNavigation, _session
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    await _cart(db, restaurant, menu, takeaway=False)

    nav = CartNavigation(db)
    replies = await nav.handle(restaurant, DINER, render.TAKEAWAY)

    assert replies, "collecting must answer with something"
    body = str(replies)
    assert "deliver" not in body.lower()

    session = await _session(db, restaurant.id, DINER)
    assert session.stage != ADDRESS_STAGE


async def test_changing_your_mind_back_to_delivery_restores_the_fee(
    db, restaurant, menu
):
    """⚠️ THE CART OUTLIVES THE TAP, SO THE TAP HAS TO SAY WHAT IT MEANT.

    Tapping "I'll collect" and then coming back to "Deliver to me" must not
    leave `takeaway` on the cart — the bill would silently keep no delivery
    line for a diner who is sitting at home waiting.
    """
    from app.chat.navigation import CartNavigation
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    svc, cart = await _cart(db, restaurant, menu, takeaway=True)

    nav = CartNavigation(db)
    await nav._checkout(restaurant, DINER)

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is FulfilmentMode.delivery
    totals = await svc.calculate_totals(cart, restaurant.id)
    assert totals.unpriced_delivery
    assert not totals.takeaway


async def test_the_placed_order_carries_the_mode_and_no_delivery(
    db, restaurant, menu
):
    """⚠️ THE ORDER IS WHAT EVERY LATER SURFACE READS — the kitchen board, the
    rider guard, the notification wording. A cart that knew it was a collection
    and an order that did not would put the whole feature one query away from
    forgetting."""
    from sqlalchemy import select

    from app.chat import render
    from app.chat.navigation import CartNavigation
    from app.models.order import Order
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    await _cart(db, restaurant, menu, takeaway=False)

    await CartNavigation(db).handle(restaurant, DINER, render.TAKEAWAY)

    order = (await db.execute(select(Order))).scalars().one()
    assert order.fulfilment_mode is FulfilmentMode.takeaway
    assert order.delivery_paise == 0
    assert order.delivery_address_text is None
    assert order.total_paise == (
        order.subtotal_paise + order.tax_paise + order.service_paise
    )


async def test_a_delivery_order_still_records_delivery(db, restaurant, menu):
    """The other half. A guard that stamped everything `takeaway` would pass
    the test above and silently strand every real delivery."""
    from sqlalchemy import select

    from app.chat.address import AddressBook
    from app.chat.navigation import CartNavigation
    from app.models.order import Order

    await _cart(db, restaurant, menu, takeaway=False)
    address = await AddressBook(db).remember(
        restaurant.id, DINER, "12 Road No 1, Banjara Hills"
    )
    await CartNavigation(db).place(restaurant, DINER, address)

    order = (await db.execute(select(Order))).scalars().one()
    assert order.fulfilment_mode is FulfilmentMode.delivery


# ------------------------------------------------------- what the diner hears


async def test_collecting_earns_a_ready_message_and_delivering_does_not(
    db, restaurant, menu
):
    """⚠️ THIS MODULE'S OWN TEST, APPLIED — NOT AN EXCEPTION TO IT.

    `notify._KINDS` dropped `ready` because the live tracker already shows it
    and nothing is asked of a diner whose rider is coming either way. For a
    collection `ready` is the one moment the diner must ACT, and a flow is PULL:
    somebody who does not know their food is waiting has no reason to open
    anything.
    """
    from app.models.notification import NotificationKind
    from app.models.order import Order, OrderStatus
    from app.orders import notify

    order = Order(
        restaurant_id=restaurant.id, code="NDTK01", diner_wa_id=DINER,
        status=OrderStatus.ready, subtotal_paise=40000, tax_paise=2000,
        delivery_paise=0, service_paise=750, total_paise=42750,
        fulfilment_mode=FulfilmentMode.takeaway,
    )
    message = notify.for_status_change(order, restaurant.name, 30)
    assert message is not None
    assert message.kind is NotificationKind.order_ready
    assert "collect" in message.body.lower()
    assert restaurant.name in message.body

    order.fulfilment_mode = FulfilmentMode.delivery
    assert notify.for_status_change(order, restaurant.name, 30) is None


async def test_a_cancelled_collection_is_not_told_about_a_delivery(
    db, restaurant, menu
):
    """⚠️ THE KIND OF WRONG THAT READS AS A SYSTEM TALKING PAST YOU. Somebody
    who was going to drive over is told nothing will be delivered."""
    from app.models.order import CancelledBy, Order, OrderStatus
    from app.orders import notify

    order = Order(
        restaurant_id=restaurant.id, code="NDTK02", diner_wa_id=DINER,
        status=OrderStatus.cancelled, cancelled_by=CancelledBy.diner,
        subtotal_paise=40000, tax_paise=2000, delivery_paise=0,
        service_paise=750, total_paise=42750,
        fulfilment_mode=FulfilmentMode.takeaway,
    )
    body = notify.for_status_change(order, restaurant.name, 30).body
    assert "deliver" not in body.lower()
    assert "collect" in body.lower()


async def test_the_tracker_and_the_labels_speak_of_collection(db, restaurant):
    """`completed` must not read "delivered" for food nobody delivered."""
    from app.models.order import Order, OrderStatus, status_label

    order = Order(
        restaurant_id=restaurant.id, code="NDTK03", diner_wa_id=DINER,
        status=OrderStatus.completed, subtotal_paise=1, tax_paise=0,
        delivery_paise=0, service_paise=0, total_paise=1,
        fulfilment_mode=FulfilmentMode.takeaway,
    )
    assert status_label(order) == "collected"
    order.status = OrderStatus.ready
    assert status_label(order) == "ready for you to collect"

    order.fulfilment_mode = FulfilmentMode.delivery
    order.status = OrderStatus.completed
    assert status_label(order) == "delivered"


# ------------------------------------------------------ turning it on at all


async def test_a_kitchen_switched_to_collection_only_stops_asking(
    db, restaurant, menu
):
    """⚠️ `takeaway_only` MUST NOT ASK. A question with one possible answer is
    a screen nobody should have to tap through — and the button still reads
    "Place order", because from the diner's side nothing has changed except
    where the tap goes."""
    from app.chat.navigation import CartNavigation
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.takeaway_only
    await db.commit()
    await _cart(db, restaurant, menu, takeaway=False)

    replies = await CartNavigation(db).summary(restaurant.id, DINER)
    buttons = replies[0]["interactive"]["action"]["buttons"]

    assert [b["reply"]["title"] for b in buttons] == [
        "Place order", "Refresh order",
    ]
    assert buttons[0]["reply"]["id"] == "takeaway"


async def test_switching_the_offer_does_not_reprice_a_cart_in_flight(
    db, restaurant, menu
):
    """⚠️ THE OFFER GOVERNS WHAT IS OFFERED NEXT, NOT WHAT WAS ALREADY ANSWERED.

    Re-pricing a cart underneath somebody is how a total changes between the
    screen they read and the button they press.
    """
    from app.models.restaurant import FulfilmentModes

    svc, cart = await _cart(db, restaurant, menu, takeaway=True)
    before = await svc.calculate_totals(cart, restaurant.id)

    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    after = await svc.calculate_totals(
        await svc.get_cart(restaurant.id, DINER), restaurant.id
    )
    assert after.total_paise == before.total_paise
    assert after.takeaway
