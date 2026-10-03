"""Who pays NOKVO's platform fee — the diner, or the kitchen.

HOW MUCH the fee is, which since §187 depends on the fulfilment mode, is
`tests/cart/test_collection_fee.py`. Every order in this file is a delivery, so
the figure throughout is `DELIVERY_PLATFORM_FEE_PAISE`.

THE TEST THAT MATTERS MOST IS `test_nokvo_is_paid_its_fee_even_when_the_kitchen_bears_it`.
The whole design rests on one hop: `CartTotals.platform_fee_paise` (NOKVO's
revenue) lands on `orders.service_paise`, while `CartTotals.service_paise` (the
diner's charge) is what reaches a screen. They are the same number on most
orders and differ by exactly the fee on the orders this feature creates — so the
natural-looking `service_paise=totals.service_paise` would hand NOKVO ₹0 and
the restaurant the entire total, **with no symptom anywhere**. No screen would
change, no order would fail, and a month of settlements would quietly be a fee
an order light.

The second group is the one the feature was asked for: a diner whose restaurant
bears the fee must never be shown it. That is checked on every surface that
words a total, because there are six of them and each had the fee hard-coded.
"""

from __future__ import annotations

import pytest

from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE, CartService
from app.core.money import includes_phrase, rupees
from app.models.order import CancelledBy, OrderStatus
from app.orders import payments
from app.orders.service import OrderService

from tests.cart.conftest import DINER


@pytest.fixture
def carts(db):
    return CartService(db)


@pytest.fixture
def orders(db):
    return OrderService(db)


async def _bears(db, restaurant, value: bool = True):
    restaurant.fee_borne_by_restaurant = value
    await db.commit()


async def _stock_cart(carts, restaurant, menu):
    """1 biryani (320) + 2 naan (120) = 440, over the ₹200 minimum."""
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)


async def _rows(cart):
    """Cart lines in the shape the renderers read.

    `render.cart_summary` returns an "empty cart" message for an empty list, so
    a real line is what actually exercises the money block. Same shape
    `tests/cart/test_takeaway.py` builds, for the same reason.
    """
    return [
        type(
            "Line",
            (),
            {
                "name": "Chicken Biryani",
                "quantity": item.quantity,
                "line_total_paise": item.line_total_paise,
                "unit_price_paise": item.unit_price_paise,
                "cart_item_id": item.id,
                "customizations": {},
            },
        )()
        for item in cart.items
    ]


# ------------------------------------------------------------------- totals


async def test_the_diner_pays_the_fee_by_default(carts, restaurant, menu):
    """⚠️ THE REGRESSION GUARD FOR EVERY EXISTING RESTAURANT. Not one row on
    the platform has this switched on, so the default must be exactly what
    §19 shipped."""
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    assert totals.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert totals.platform_fee_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert totals.fee_borne_by_restaurant is False
    # 44000 + 2200 tax + 750 fee. No delivery on an addressless cart (§146).
    assert totals.total_paise == 46950


async def test_a_kitchen_that_bears_it_charges_the_diner_nothing(
    carts, db, restaurant, menu
):
    """The fee leaves the diner's total AND the diner's view of it."""
    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    # Nothing charged, nothing to show.
    assert totals.service_paise == 0
    # But NOKVO's fee is still a fact about this order.
    assert totals.platform_fee_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert totals.fee_borne_by_restaurant is True
    # ₹7.50 lighter than the test above, and that is the entire diner-visible
    # effect of the switch.
    assert totals.total_paise == 46200


async def test_an_empty_cart_is_charged_no_fee_either_way(
    carts, db, restaurant, menu
):
    """Both numbers go to zero: there is no order to charge for. The empty-cart
    rule predates this feature and must not become conditional on it."""
    for bears in (False, True):
        await _bears(db, restaurant, bears)
        cart = await carts.get_cart(restaurant.id, DINER, create=True)
        totals = await carts.calculate_totals(cart, restaurant.id)
        assert (totals.service_paise, totals.platform_fee_paise) == (0, 0)


# --------------------------------------------------------- the money, frozen


async def test_nokvo_is_paid_its_fee_even_when_the_kitchen_bears_it(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE ONE THAT WOULD HAVE BEEN A SILENT REVENUE LOSS.

    `orders.service_paise` is NOKVO's revenue and `restaurant_share_paise()` is
    `total − service`, so this column is what actually moves the money out of
    the kitchen's share. Writing the diner's charge here instead would be
    invisible: the screens are identical, the order places, and NOKVO simply
    earns nothing on every order from every kitchen that uses this feature.
    """
    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)

    order = await orders.place_order(restaurant.id, DINER)

    # NOKVO's cut is on the row in full...
    assert order.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    # ...the diner was charged none of it...
    assert order.diner_fee_paise == 0
    assert order.total_paise == 46200
    # ...and the kitchen's share is ₹7.50 short of what the diner paid, which
    # is precisely what "the restaurant bears it" means.
    assert payments.restaurant_share_paise(order) == 46200 - DELIVERY_PLATFORM_FEE_PAISE


async def test_the_kitchen_keeps_the_whole_bill_when_the_diner_pays(
    orders, carts, restaurant, menu
):
    """The other half of the same arithmetic, unchanged since §19: the share is
    the bill minus a fee the diner added to it, so the kitchen nets its food."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    assert order.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert order.diner_fee_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert payments.restaurant_share_paise(order) == 46950 - DELIVERY_PLATFORM_FEE_PAISE == 46200


async def test_the_answer_is_frozen_onto_the_order(
    orders, carts, db, restaurant, menu
):
    """⚠️ A SWITCH FLIPPED TOMORROW MUST NOT RESTATE A BILL PAID TODAY.

    Same rule as `orders.tax_included`. Without the frozen column, a receipt
    reprinted after the owner changed their mind would show a diner a fee they
    never paid — or hide one they did.
    """
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    assert order.fee_borne_by_restaurant is False
    assert order.diner_fee_paise == DELIVERY_PLATFORM_FEE_PAISE

    # The owner changes their mind after the order was paid for.
    await _bears(db, restaurant)
    await db.refresh(order)

    assert order.fee_borne_by_restaurant is False
    assert order.diner_fee_paise == DELIVERY_PLATFORM_FEE_PAISE


# ------------------------------------------------------------- the refund


async def test_a_cancelling_diner_is_refunded_in_full_when_the_kitchen_bore_it(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE BUG THIS FEATURE WOULD HAVE SHIPPED.

    The v3 terms retain the charge when a diner cancels, and
    `_refund_amount` implemented that as `total − service_paise`. On a kitchen
    that bears the fee, `service_paise` is still ₹7.50 while the diner was
    charged ₹0 — so the diner would be docked ₹7.50 of money they *did* pay,
    for a charge they did not. A fee you never paid cannot be forfeited.
    """
    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    order.cancelled_by = CancelledBy.diner
    await db.commit()

    assert payments.refundable_paise(order) == order.total_paise


async def test_a_cancelling_diner_still_forfeits_a_fee_they_paid(
    orders, carts, db, restaurant, menu
):
    """The v3 rule itself is untouched where the diner actually paid the fee."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    order.cancelled_by = CancelledBy.diner
    await db.commit()

    assert payments.refundable_paise(order) == order.total_paise - DELIVERY_PLATFORM_FEE_PAISE


async def test_a_restaurant_cancellation_is_always_refunded_in_full(
    orders, carts, db, restaurant, menu
):
    """Unchanged, and worth pinning beside the two above: the retention applies
    to a DINER's cancellation. Billing somebody for our own supply-side failure
    was already refused."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    order.cancelled_by = CancelledBy.restaurant
    await db.commit()

    assert payments.refundable_paise(order) == order.total_paise


# ------------------------------------------------------- what the diner reads


@pytest.mark.parametrize(
    ("fee", "delivery", "expected"),
    [
        (750, True, "tax, delivery and the ₹7.50 platform fee"),
        (750, False, "tax and the ₹7.50 platform fee"),
        # ⚠️ NO DANGLING COMMA AND NO "₹0". Conditionalising five f-strings by
        # hand is what this function exists to avoid, and "including tax,
        # delivery." was the exact shape that would have shipped.
        (0, True, "tax and delivery"),
        (0, False, "tax"),
    ],
)
def test_the_phrase_omits_a_fee_the_diner_is_not_paying(fee, delivery, expected):
    assert includes_phrase(fee, delivery=delivery) == expected


async def test_no_screen_mentions_a_fee_the_kitchen_bore(
    carts, db, restaurant, menu
):
    """⚠️ ALL SIX SURFACES, BECAUSE EACH HAD THE FEE HARD-CODED.

    The WhatsApp summary, both Flow cart screens, the address screen and the
    collection screen all word a total. "Shouldn't be shown to the customer" is
    only true if it is true of every one of them, so this asserts the absence
    rather than trusting six edits.
    """
    from app.chat import flow, order_flow_v2 as v2, order_flow_v3 as v3, render

    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    rows = await _rows(cart)
    summary = render.cart_summary(rows, totals)
    rendered = [
        str(summary),
        str(flow.screen_data(rows, totals, [])),
        str(v2.address_data(totals, [], "https://x/legal")),
        str(v2.money_lines(totals, paying=True)),
        str(v3.cart_data([], totals)),
        str(
            v3.collect_data(
                totals,
                "https://x/legal",
                restaurant_name="K",
                taste_consented=False,
            )
        ),
    ]
    for screen in rendered:
        assert "platform fee" not in screen.lower(), screen
        assert "7.50" not in screen, screen
        # "service fee" too: the old label must not survive anywhere a diner reads.
        assert "service fee" not in screen.lower(), screen


async def test_the_fee_is_still_named_on_every_screen_when_the_diner_pays(
    carts, restaurant, menu
):
    """The mirror of the test above. A feature that hid the fee from everybody
    would pass that one and be a ₹7.50 surprise on the bill — which is the
    complaint `render.cart_summary` says it exists to prevent."""
    from app.chat import render

    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    body = str(render.cart_summary(await _rows(cart), totals))
    assert "Platform fee ₹7.50" in body


async def test_the_flow_slot_falls_back_to_a_published_value(
    carts, db, restaurant, menu
):
    """⚠️ `EMPTY`, NOT A LAYOUT CHANGE, AND THAT IS A DEPLOYMENT CONSTRAINT.

    `fee_line` is a fixed slot in a PUBLISHED Flow, and republishing one is the
    single irreversible act in this repository. `confirm_data` has defaulted
    that slot to `EMPTY` since it was written, so "-" is a value the live Flow
    already renders — which is why hiding the fee here needs no republish and
    introduces no screen nobody has seen.
    """
    from app.chat import order_flow_v2 as v2

    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    lines = v2.money_lines(totals, paying=True)
    assert lines["fee_line"] == v2.EMPTY
    # Never an empty string: §44 records that Flow JSON 6.0 rejects one.
    assert lines["fee_line"] != ""


# ---------------------------------------------------- the diner's documents


async def test_the_cancellation_message_promises_a_full_refund(
    orders, carts, db, restaurant, menu
):
    """The sentence and the arithmetic read the same property, so they cannot
    disagree about what this diner was charged."""
    from app.orders import notify

    await _bears(db, restaurant)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    message = notify.payment_received(order, "Test Kitchen", 30)
    assert "refunded in full" in message.body
    assert "platform fee" not in message.body


async def test_the_cancellation_message_names_the_fee_when_the_diner_paid_it(
    orders, carts, db, restaurant, menu
):
    """⚠️ **BOTH HALVES OF THE RULE, AND THE REFUND FIGURE ITSELF (§188).**

    This sentence used to name only the fee it keeps. The half that costs the
    diner something is the half they are most likely to misread: told what is
    retained and nothing else, somebody cannot tell whether the rest comes back
    in full, in part, or at the kitchen's discretion — while the customer terms
    promise all of it less that fee.

    The amount is asserted against `refundable_if_diner_cancels`, not against a
    literal: a message naming a figure the refund will not pay is worse than one
    naming none, so the test pins that they are the SAME function's answer.
    """
    from app.orders import notify
    from app.orders.payments import refundable_if_diner_cancels

    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    message = notify.payment_received(order, "Test Kitchen", 30)
    assert "everything except the ₹7.50 platform fee comes back" in message.body
    assert rupees(refundable_if_diner_cancels(order)) in message.body
    # 46950 paid, 750 kept.
    assert "₹462" in message.body


async def test_the_promised_refund_is_the_one_the_refund_pays(
    orders, carts, db, restaurant, menu
):
    """⚠️ **THE DRIFT THIS GUARDS IS A PRODUCT THAT LIES ABOUT MONEY.** The
    confirmation promises a figure before the diner presses Cancel and
    `refundable_paise` pays one after. Two subtractions would agree today and
    the day either moved, the message would name an amount Cashfree does not
    send — which a diner reads as a short refund and disputes.

    So the diner-cancellation rule lives in ONE function and both read it.
    """
    from app.orders import payments

    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    promised = payments.refundable_if_diner_cancels(order)

    order.cancelled_by = CancelledBy.diner
    await db.commit()

    assert payments.refundable_paise(order) == promised


async def test_a_restaurant_cancellation_does_not_change_what_was_promised(
    orders, carts, db, restaurant, menu
):
    """⚠️ **THE TWO FUNCTIONS ANSWER DIFFERENT QUESTIONS, ON PURPOSE.**
    `refundable_if_diner_cancels` is a hypothetical and must not consult
    `cancelled_by`; `refundable_paise` must. Collapsing them would either refund
    a rejected diner short of the fee, or promise a full refund to somebody
    about to forfeit one.
    """
    from app.orders import payments

    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    order.cancelled_by = CancelledBy.restaurant
    await db.commit()

    assert payments.refundable_paise(order) == order.total_paise
    assert payments.refundable_if_diner_cancels(order) == (
        order.total_paise - DELIVERY_PLATFORM_FEE_PAISE
    )
