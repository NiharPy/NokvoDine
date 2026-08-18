"""Order-level cancellation and reorder — the decisions before any write.

The load-bearing property is negative: **"cancel my order" must never touch the
cart.** `app/cart/intents.py` has always refused to map that intent to a cart
operation, and this is the layer that has to keep the promise — a diner with no
order who says "cancel my order" and loses their cart has been failed twice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.models.order import Order, OrderItem, OrderStatus
from app.orders.lifecycle import (
    DINER_CANCELLABLE_FROM,
    LOOKBACK_HOURS,
    CancelDecision,
    OrderLifecycle,
)
from tests.cart.conftest import DINER


async def _order(db, restaurant_id, code, status, menu, *, age_hours=0.0, items=None):
    order = Order(
        restaurant_id=restaurant_id,
        code=code,
        diner_wa_id=DINER,
        status=status,
        subtotal_paise=34000,
        tax_paise=1700,
        delivery_paise=3900,
        total_paise=39600,
        is_demo=False,
        created_at=datetime.now(UTC) - timedelta(hours=age_hours),
    )
    order.items = [
        OrderItem(menu_item_id=mid, name=name, price_paise=34000, qty=qty)
        for mid, name, qty in (items or [(menu["chicken_biryani"].id, "Chicken Biryani", 2)])
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


# --------------------------------------------------------------- cancellation
async def test_no_order_means_nothing_to_cancel_and_the_cart_is_untouched(
    db, restaurant, menu
):
    """THE test of this module. A cancellation request with no order must not be
    quietly reinterpreted as emptying the cart."""
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2, {})
    before = await CartService(db).get_cart(restaurant.id, DINER)
    assert before is not None and len(before.items) == 1

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )
    assert outcome.decision is CancelDecision.nothing_to_cancel

    after = await CartService(db).get_cart(restaurant.id, DINER)
    assert after is not None and len(after.items) == 1, "the cart was touched"
    assert "cart" in outcome.message.lower(), (
        "the reply should offer the cart as what they might have meant"
    )


async def test_one_new_order_asks_before_cancelling(db, restaurant, menu):
    """Confirmation is required, for the same reason CART_CLEAR requires it —
    only more so, because a wrongly cancelled order is someone's dinner."""
    order = await _order(db, restaurant.id, "ND100001", OrderStatus.new, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(restaurant.id, DINER)
    assert outcome.decision is CancelDecision.needs_confirmation
    assert outcome.candidates == ["ND100001"]

    await db.refresh(order)
    assert order.status is OrderStatus.new, "an unconfirmed request cancelled it"


async def test_a_confirmed_cancellation_goes_through(db, restaurant, menu):
    order = await _order(db, restaurant.id, "ND100002", OrderStatus.new, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )
    assert outcome.decision is CancelDecision.cancelled
    await db.refresh(order)
    assert order.status is OrderStatus.cancelled
    assert order.code in outcome.message


@pytest.mark.parametrize(
    "status", [OrderStatus.preparing, OrderStatus.out_for_delivery]
)
async def test_the_kitchen_having_started_refuses_and_changes_nothing(
    db, restaurant, menu, status
):
    """The business rule. And the refusal must be distinguishable from "you have
    no order" — telling someone with food in the oven that they have no order is
    worse than either answer alone."""
    order = await _order(db, restaurant.id, "ND100003", status, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )
    assert outcome.decision is CancelDecision.too_late
    await db.refresh(order)
    assert order.status is status, "a too-late request still changed the order"
    assert "restaurant" in outcome.message.lower()


async def test_several_cancellable_orders_asks_which_and_cancels_neither(
    db, restaurant, menu
):
    """The order-level version of an ambiguous referent. Guessing which order
    someone meant is exactly what the cart resolver refuses to do."""
    a = await _order(db, restaurant.id, "ND100004", OrderStatus.new, menu)
    b = await _order(db, restaurant.id, "ND100005", OrderStatus.new, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )
    assert outcome.decision is CancelDecision.ambiguous
    assert set(outcome.candidates) == {"ND100004", "ND100005"}
    assert "ND100004" in outcome.message and "ND100005" in outcome.message

    for order in (a, b):
        await db.refresh(order)
        assert order.status is OrderStatus.new, f"{order.code} was cancelled anyway"


async def test_an_already_cancelled_order_is_not_a_candidate(db, restaurant, menu):
    await _order(db, restaurant.id, "ND100006", OrderStatus.cancelled, menu)
    outcome = await OrderLifecycle(db).plan_cancellation(restaurant.id, DINER)
    assert outcome.decision is CancelDecision.nothing_to_cancel


async def test_a_stale_order_is_out_of_reach(db, restaurant, menu):
    """A `new` order from last month is abandoned data, not a pending meal."""
    await _order(
        db, restaurant.id, "ND100007", OrderStatus.new, menu,
        age_hours=LOOKBACK_HOURS + 5,
    )
    outcome = await OrderLifecycle(db).plan_cancellation(restaurant.id, DINER)
    assert outcome.decision is CancelDecision.nothing_to_cancel


async def test_the_diner_rule_is_stricter_than_the_services(db):
    """Two different rights, deliberately not one shared constant.

    A restaurant must be able to cancel an order it cannot fulfil even after
    starting it; a diner may not.
    """
    from app.orders.service import _CANCELLABLE_FROM

    assert DINER_CANCELLABLE_FROM == frozenset({OrderStatus.new})
    assert DINER_CANCELLABLE_FROM < _CANCELLABLE_FROM


async def test_another_restaurants_order_cannot_be_cancelled(
    db, restaurant, other_restaurant, menu, other_menu
):
    """Orders stay tenant-scoped. The taste graph's exception is for derived
    attributes only."""
    order = await _order(db, other_restaurant.id, "ND100008", OrderStatus.new, other_menu,
                         items=[(other_menu["chicken_biryani"].id, "Chicken Biryani", 1)])

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )
    assert outcome.decision is CancelDecision.nothing_to_cancel
    await db.refresh(order)
    assert order.status is OrderStatus.new


# -------------------------------------------------------------------- reorder
async def test_reorder_repeats_the_last_order(db, restaurant, menu):
    await _order(
        db, restaurant.id, "ND200001", OrderStatus.completed, menu,
        items=[(menu["chicken_biryani"].id, "Chicken Biryani", 2),
               (menu["butter_naan"].id, "Butter Naan", 1)],
    )
    outcome = await OrderLifecycle(db).plan_reorder(restaurant.id, DINER)

    assert outcome.source_code == "ND200001"
    assert {(l.name, l.quantity) for l in outcome.lines} == {
        ("Chicken Biryani", 2), ("Butter Naan", 1)
    }
    assert outcome.unavailable == []


async def test_an_unavailable_dish_is_dropped_AND_named(db, restaurant, menu):
    """Quietly shipping a smaller order is the failure mode here. "Your usual,
    minus the naan which is off today" is a good answer."""
    await _order(
        db, restaurant.id, "ND200002", OrderStatus.completed, menu,
        items=[(menu["chicken_biryani"].id, "Chicken Biryani", 1),
               (menu["butter_naan"].id, "Butter Naan", 1)],
    )
    menu["butter_naan"].available = False
    await db.commit()

    outcome = await OrderLifecycle(db).plan_reorder(restaurant.id, DINER)
    assert [l.name for l in outcome.lines] == ["Chicken Biryani"]
    assert outcome.unavailable == ["Butter Naan"]


async def test_a_cancelled_order_is_never_the_reorder_source(db, restaurant, menu):
    await _order(db, restaurant.id, "ND200003", OrderStatus.completed, menu)
    await _order(db, restaurant.id, "ND200004", OrderStatus.cancelled, menu)

    outcome = await OrderLifecycle(db).plan_reorder(restaurant.id, DINER)
    assert outcome.source_code == "ND200003"


async def test_no_history_means_an_empty_reorder(db, restaurant):
    outcome = await OrderLifecycle(db).plan_reorder(restaurant.id, DINER)
    assert outcome.is_empty
    assert outcome.source_code is None


async def test_reorder_never_places_an_order(db, restaurant, menu):
    """It proposes lines the diner confirms. Placement stays the single existing
    path through `OrderService.place_order()`."""
    await _order(db, restaurant.id, "ND200005", OrderStatus.completed, menu)
    before = len((await db.execute(select(Order))).scalars().all())

    await OrderLifecycle(db).plan_reorder(restaurant.id, DINER)

    after = len((await db.execute(select(Order))).scalars().all())
    assert after == before, "plan_reorder created an order"


async def test_an_older_cancellable_order_is_not_cancelled_instead_of_the_current_one(
    db, restaurant, menu
):
    """Found live, and it was the worst kind of bug: silent success on the wrong
    thing.

    The diner's current order was already `preparing`, and an older order was
    still `new`. Asked to "cancel my order", the first version scanned for
    anything cancellable, found the old one, and cancelled it — refusing nothing
    and reporting success for an order the diner was not thinking about.

    Nobody means "the oldest thing you still have open".
    """
    old = await _order(
        db, restaurant.id, "ND300001", OrderStatus.new, menu, age_hours=6
    )
    current = await _order(
        db, restaurant.id, "ND300002", OrderStatus.preparing, menu, age_hours=1
    )

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True
    )

    assert outcome.decision is CancelDecision.too_late
    assert outcome.order is not None and outcome.order.code == "ND300002", (
        "the refusal must name the order the diner actually meant"
    )
    for order in (old, current):
        await db.refresh(order)
    assert old.status is OrderStatus.new, "an older order was cancelled instead"
    assert current.status is OrderStatus.preparing


async def test_a_finished_order_does_not_shadow_a_live_one(db, restaurant, menu):
    """A `completed` order is not "live", so a newer completed order must not
    make an older cancellable one unreachable."""
    pending = await _order(
        db, restaurant.id, "ND300003", OrderStatus.new, menu, age_hours=3
    )
    await _order(
        db, restaurant.id, "ND300004", OrderStatus.completed, menu, age_hours=1
    )

    outcome = await OrderLifecycle(db).plan_cancellation(restaurant.id, DINER)
    assert outcome.decision is CancelDecision.needs_confirmation
    assert outcome.candidates == ["ND300003"]
    await db.refresh(pending)
    assert pending.status is OrderStatus.new


# --------------------------------------------------------------- modification
async def test_modification_never_edits_a_placed_order(db, restaurant, menu):
    """Decided 2026-08-19: refuse at every status.

    Cancel-and-replace was rejected because it destroys a real order first — a
    diner who stops replying halfway is left with neither, which is worse than a
    phone call.
    """
    for status in (
        OrderStatus.new,
        OrderStatus.preparing,
        OrderStatus.out_for_delivery,
    ):
        order = await _order(
            db, restaurant.id, f"ND4{status.value[:5]}", status, menu
        )
        # Scalars only. Touching `order.items` after a refresh triggers lazy
        # relationship IO, which outside a greenlet surfaces as MissingGreenlet
        # rather than as the assertion you cared about.
        before = (order.status, order.total_paise, order.subtotal_paise)

        outcome = await OrderLifecycle(db).plan_modification(restaurant.id, DINER)
        assert outcome.decision is CancelDecision.too_late
        assert "call you" in outcome.message

        await db.refresh(order)
        assert (order.status, order.total_paise, order.subtotal_paise) == before, (
            f"a modification changed a {status.value} order"
        )
        order.status = OrderStatus.cancelled  # clear the field for the next loop
        await db.commit()


async def test_modification_with_no_live_order_points_at_the_cart(db, restaurant):
    """If there is no order, they were talking about their cart — and the reply
    should say so rather than leaving them stuck."""
    outcome = await OrderLifecycle(db).plan_modification(restaurant.id, DINER)
    assert outcome.decision is CancelDecision.nothing_to_cancel
    assert "cart" in outcome.message.lower()


# ------------------------------------------------- cancelling a named order
async def test_a_tapped_code_narrows_the_ambiguous_case(db, restaurant, menu):
    """Two cancellable orders, the diner taps one. Only that one goes."""
    first = await _order(db, restaurant.id, "ND500001", OrderStatus.new, menu)
    second = await _order(db, restaurant.id, "ND500002", OrderStatus.new, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True, code="ND500001"
    )
    assert outcome.decision is CancelDecision.cancelled

    for order in (first, second):
        await db.refresh(order)
    assert first.status is OrderStatus.cancelled
    assert second.status is OrderStatus.new, "the other order was cancelled too"


async def test_a_tapped_code_is_not_an_authorisation(db, restaurant, other_restaurant,
                                                     menu, other_menu):
    """A button is a convenience. The code still has to be this diner's order at
    this restaurant, and still cancellable."""
    theirs = await _order(
        db, other_restaurant.id, "ND500003", OrderStatus.new, other_menu,
        items=[(other_menu["chicken_biryani"].id, "Chicken Biryani", 1)],
    )

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True, code="ND500003"
    )
    assert outcome.decision is CancelDecision.nothing_to_cancel

    await db.refresh(theirs)
    assert theirs.status is OrderStatus.new


async def test_a_tapped_code_cannot_revive_a_too_late_order(db, restaurant, menu):
    order = await _order(db, restaurant.id, "ND500004", OrderStatus.preparing, menu)

    outcome = await OrderLifecycle(db).plan_cancellation(
        restaurant.id, DINER, confirmed=True, code="ND500004"
    )
    assert outcome.decision is CancelDecision.too_late

    await db.refresh(order)
    assert order.status is OrderStatus.preparing
