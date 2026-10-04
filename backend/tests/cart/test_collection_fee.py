"""The platform fee on an order the diner collects — ₹5, not ₹7.50 (§187).

⚠️ **THE HOP THIS FILE GUARDS IS THE ONE `test_platform_fee.py` GUARDS, IN THE
OTHER DIRECTION.** There, writing the wrong field would have handed NOKVO ₹0.
Here, reading a constant instead of the order's own fee would hand NOKVO ₹7.50
on a collection the diner was charged ₹5 for — so the kitchen's share would be
₹2.50 light on every collection, with no screen changing and no order failing.
The money arithmetic reads `orders.service_paise` throughout, which is why it
needed no edit at all; these tests are what says so.

⚠️ **AND THE FEE IS NOT A DISCOUNT ON THE FOOD.** `tests/cart/test_takeaway.py`
pins the other half — subtotal and tax are identical in both modes, and only
delivery and the fee may differ.
"""

from __future__ import annotations

import pytest

from app.cart.service import (
    DELIVERY_PLATFORM_FEE_PAISE,
    DINE_IN_PLATFORM_FEE_PAISE,
    TAKEAWAY_PLATFORM_FEE_PAISE,
    CartService,
    platform_fee_for,
)
from app.core.money import includes_phrase
from app.models.order import CancelledBy, FulfilmentMode
from app.orders import payments
from app.orders.service import OrderService

from tests.cart.conftest import DINER


@pytest.fixture
def carts(db):
    return CartService(db)


@pytest.fixture
def orders(db):
    return OrderService(db)


async def _stock_cart(carts, restaurant, menu, *, takeaway: bool, db=None):
    """1 biryani (320) + 2 naan (120) = 440, over the ₹200 minimum.

    The same cart `test_platform_fee.py` builds, so the totals below can be
    compared against that file's figures line for line: 44000 food, 2200 tax,
    no delivery on an addressless cart (§146).
    """
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    cart = await carts.get_cart(restaurant.id, DINER)
    if takeaway:
        cart.fulfilment_mode = FulfilmentMode.takeaway
        await db.commit()
        cart = await carts.get_cart(restaurant.id, DINER)
    return cart


# ------------------------------------------------------------------- the two


def test_the_figures_and_the_only_place_they_are_chosen_between():
    """⚠️ **THE RESOLVER, NOT THE CONSTANTS, IS WHAT CALLERS MUST USE.** Three
    constants and a conditional at each call site is three answers waiting to
    disagree — the same argument `CartService`'s docstring makes about prices
    coming from the database and nowhere else.

    ₹5 < ₹7.50 is asserted rather than only the literals: swapping the
    constants is the one mistake here that would read as correct everywhere.

    ⚠️ **IT TAKES A MODE, AND IT USED TO TAKE `*, takeaway: bool`.** §187 had two
    figures and a boolean could express them; §190 added a third and a boolean
    cannot. This test is where that signature change is visible.
    """
    assert platform_fee_for(FulfilmentMode.delivery) == DELIVERY_PLATFORM_FEE_PAISE == 750
    assert platform_fee_for(FulfilmentMode.takeaway) == TAKEAWAY_PLATFORM_FEE_PAISE == 500
    assert platform_fee_for(FulfilmentMode.dine_in) == DINE_IN_PLATFORM_FEE_PAISE == 500
    assert platform_fee_for(FulfilmentMode.takeaway) < platform_fee_for(
        FulfilmentMode.delivery
    )
    # ⚠️ A COLLECTION AND A SITTING COST THE SAME AND ARE STILL NOT THE SAME
    # THING: dine-in is charged ONCE PER SITTING and always borne by the
    # restaurant, neither of which this function can express. Asserting the
    # equality here stops somebody collapsing the two constants into one on the
    # grounds that they are currently equal.
    assert DINE_IN_PLATFORM_FEE_PAISE == TAKEAWAY_PLATFORM_FEE_PAISE


# ----------------------------------------------------------------- the cart


async def test_a_collection_is_charged_five_rupees(carts, db, restaurant, menu):
    """Both fields, because they answer different questions and a collection
    must move both: ₹5 is what the diner pays AND what NOKVO earns."""
    cart = await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)

    totals = await carts.calculate_totals(cart, restaurant.id)

    assert totals.takeaway is True
    assert totals.service_paise == TAKEAWAY_PLATFORM_FEE_PAISE
    assert totals.platform_fee_paise == TAKEAWAY_PLATFORM_FEE_PAISE
    # 44000 + 2200 tax + 500 fee, and no delivery line on a collection (§169).
    assert totals.delivery_paise == 0
    assert totals.total_paise == 46700


async def test_a_delivery_is_still_charged_seven_fifty(carts, restaurant, menu):
    """⚠️ THE REGRESSION GUARD FOR EVERY ORDER ON THE PLATFORM. Collections are
    a minority of orders; a change that quietly repriced deliveries too would
    cost NOKVO ₹2.50 on nearly all of them."""
    cart = await _stock_cart(carts, restaurant, menu, takeaway=False)

    totals = await carts.calculate_totals(cart, restaurant.id)

    assert totals.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert totals.platform_fee_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert totals.total_paise == 46950


async def test_an_empty_collection_cart_is_charged_no_fee(carts, db, restaurant):
    """The empty-cart rule predates both figures and must not become
    conditional on the mode: there is no order to charge for."""
    cart = await carts.get_cart(restaurant.id, DINER, create=True)
    cart.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, DINER), restaurant.id
    )

    assert (totals.service_paise, totals.platform_fee_paise) == (0, 0)


# -------------------------------------------------------- the money, frozen


async def test_the_collection_fee_is_what_lands_on_the_order(
    orders, carts, db, restaurant, menu
):
    """⚠️ **THE HOP THAT WOULD HAVE BEEN A SILENT ₹2.50 OVERCHARGE.**

    `orders.service_paise` is written from `totals.platform_fee_paise`, and
    `restaurant_share_paise()` is `total − service`. A `service_paise=750`
    written from a constant here would deduct ₹7.50 from a total that only ever
    contained ₹5 — the kitchen ₹2.50 light on every collection, nothing on any
    screen different, no order failing.
    """
    await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)

    order = await orders.place_order(restaurant.id, DINER)

    assert order.fulfilment_mode is FulfilmentMode.takeaway
    assert order.service_paise == TAKEAWAY_PLATFORM_FEE_PAISE
    assert order.diner_fee_paise == TAKEAWAY_PLATFORM_FEE_PAISE
    assert order.total_paise == 46700
    # The kitchen nets its food and its tax, and nothing more is taken.
    assert payments.restaurant_share_paise(order) == 46700 - 500 == 46200


async def test_nokvo_is_paid_five_when_the_kitchen_bears_it_on_a_collection(
    orders, carts, db, restaurant, menu
):
    """§185 and §187 crossing: the kitchen pays the fee, and on a collection the
    fee it pays is ₹5. Both features read the same two fields, so the only way
    this can be wrong is if one of them hard-coded a figure."""
    restaurant.fee_borne_by_restaurant = True
    await db.commit()
    await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)

    order = await orders.place_order(restaurant.id, DINER)

    # NOKVO's cut is on the row...
    assert order.service_paise == TAKEAWAY_PLATFORM_FEE_PAISE
    # ...the diner was charged none of it, so their total is the food and tax...
    assert order.diner_fee_paise == 0
    assert order.total_paise == 46200
    # ...and the kitchen is ₹5 short of the bill, not ₹7.50.
    assert payments.restaurant_share_paise(order) == 46200 - 500


# ------------------------------------------------------------- the refund


async def test_a_cancelling_diner_forfeits_five_on_a_collection(
    orders, carts, db, restaurant, menu
):
    """⚠️ **THE RETENTION IS READ OFF THE ORDER, WHICH IS WHY §187 CHANGED NO
    REFUND CODE.** `refundable_paise` already said so: "a constant is what a
    cart costs TODAY". Retaining ₹7.50 here would keep ₹2.50 of money this
    diner never paid us — the same shape of bug §185 caught, smaller.
    """
    await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)
    order = await orders.place_order(restaurant.id, DINER)
    order.cancelled_by = CancelledBy.diner
    await db.commit()

    assert payments.refundable_paise(order) == order.total_paise - 500 == 46200


async def test_a_collection_order_placed_before_the_change_keeps_its_own_fee(
    orders, carts, db, restaurant, menu
):
    """⚠️ **THE OLD FIGURE MUST STILL BE REFUNDABLE.** An order placed while a
    collection cost ₹7.50 carries that on its row, and §15 of the customer
    terms promises the version in force when it was placed governs it. Nothing
    reprices it, so the retention is ₹7.50 — which is what reading the row
    rather than a constant buys, stated as a test rather than as a comment.
    """
    await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)
    order = await orders.place_order(restaurant.id, DINER)

    # Exactly what a pre-§187 collection looks like on disk: ₹7.50 inside the
    # total, because that is what the diner was charged at the time.
    order.service_paise = DELIVERY_PLATFORM_FEE_PAISE
    order.total_paise = 46950
    order.cancelled_by = CancelledBy.diner
    await db.commit()

    assert payments.refundable_paise(order) == 46950 - 750 == 46200


async def test_the_confirmation_promises_back_everything_but_the_five(
    orders, carts, db, restaurant, menu
):
    """§187 and §188 crossing, on the one message that is a receipt for money
    that has actually left somebody's account.

    A collecting diner is told ₹5 is kept, not ₹7.50 — and told what comes back
    rather than only what does not. Both figures come off this order's own row,
    so neither sentence had to learn that collections are cheaper.
    """
    from app.orders import notify, payments

    await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)
    order = await orders.place_order(restaurant.id, DINER)

    body = notify.payment_received(order, "Test Kitchen", 30).body

    assert "everything except the ₹5 platform fee comes back" in body
    # 46700 paid, 500 kept, so ₹462 back — the same ₹462 a delivery of this
    # cart returns, because the diner also paid ₹2.50 less for it.
    assert "which is ₹462." in body
    assert payments.refundable_if_diner_cancels(order) == 46200
    assert "7.50" not in body


# ------------------------------------------------------- what the diner reads


def test_the_phrase_quotes_whichever_fee_it_is_handed():
    """`includes_phrase` never knew the amount and still does not — which is
    how six diner surfaces started saying ₹5 on a collection without one of
    them being edited."""
    assert includes_phrase(500, delivery=False) == "tax and the ₹5 platform fee"
    assert (
        includes_phrase(750, delivery=True)
        == "tax, delivery and the ₹7.50 platform fee"
    )


async def test_the_collection_screens_quote_five_rupees(
    carts, db, restaurant, menu
):
    """The two surfaces a collecting diner actually reads: the WhatsApp cart
    summary and the Flow's collection screen. Both take the figure from the
    totals they are given, so this is a test that the TOTALS reached them —
    ₹7.50 appearing here would mean a renderer had kept its own copy."""
    from app.chat import order_flow_v3 as v3, render

    cart = await _stock_cart(carts, restaurant, menu, takeaway=True, db=db)
    totals = await carts.calculate_totals(cart, restaurant.id)

    rows = [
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

    summary = str(render.cart_summary(rows, totals))
    collect = str(
        v3.collect_data(
            totals,
            "https://x/legal",
            restaurant_name="K",
            taste_consented=False,
        )
    )

    assert "Platform fee ₹5" in summary
    assert "the ₹5 platform fee" in collect
    for screen in (summary, collect):
        assert "7.50" not in screen, screen
