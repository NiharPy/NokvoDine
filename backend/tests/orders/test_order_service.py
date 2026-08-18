"""OrderService: durability, transactionality, and the events it emits.

The test that matters most is `test_a_failed_outbox_write_leaves_no_order`. The
entire architecture rests on the order row and the outbox row being one atomic
unit — if they can come apart, the system either loses events or announces
orders that do not exist, and every other guarantee here is decoration.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.cart.service import CartService
from app.models.order import Order, OrderItem, OrderStatus
from app.models.outbox import OutboxEvent, OutboxStatus
from app.orders.events import (
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_PLACED,
    EVENT_ORDER_STATUS_CHANGED,
)
from app.orders.service import (
    BelowMinimum,
    EmptyCart,
    InvalidTransition,
    OrderNotFound,
    OrderService,
)

from tests.cart.conftest import DINER, OTHER_DINER


@pytest.fixture
def orders(db):
    return OrderService(db)


@pytest.fixture
def carts(db):
    return CartService(db)


async def _stock_cart(carts, restaurant, menu, diner=DINER):
    """A cart over the ₹200 minimum: 1 biryani (320) + 2 naan (120) = 440."""
    await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, diner, menu["butter_naan"].id, 2)


# ------------------------------------------------------------------ placement
async def test_placing_an_order_persists_it(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    assert order.code.startswith("ND") and len(order.code) == 8
    assert order.status is OrderStatus.new
    assert order.subtotal_paise == 44000
    assert order.tax_paise == 2200
    assert order.delivery_paise == 3900
    assert order.total_paise == 50100
    assert {i.name for i in order.items} == {"Chicken Biryani", "Butter Naan"}


async def test_totals_come_from_cartservice_not_a_second_implementation(
    orders, carts, restaurant, menu
):
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    expected = await carts.calculate_totals(cart, restaurant.id)

    order = await orders.place_order(restaurant.id, DINER)
    assert order.total_paise == expected.total_paise
    assert order.tax_paise == expected.tax_paise


async def test_order_lines_are_price_snapshots(orders, carts, db, restaurant, menu):
    """A later menu price change must not rewrite a placed bill."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    original = order.total_paise

    menu["chicken_biryani"].price_paise = 99900
    await db.commit()
    await db.refresh(order)
    assert order.total_paise == original


async def test_placing_closes_the_cart(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    await orders.place_order(restaurant.id, DINER)
    assert await carts.get_cart(restaurant.id, DINER) is None


async def test_a_second_checkout_of_the_same_cart_is_impossible(
    orders, carts, restaurant, menu
):
    """The cart closes in the same transaction, so there is no double-order window."""
    await _stock_cart(carts, restaurant, menu)
    await orders.place_order(restaurant.id, DINER)
    with pytest.raises(EmptyCart):
        await orders.place_order(restaurant.id, DINER)


async def test_an_empty_cart_cannot_be_ordered(orders, restaurant):
    with pytest.raises(EmptyCart):
        await orders.place_order(restaurant.id, DINER)


async def test_below_the_minimum_is_refused_with_the_shortfall(
    orders, carts, restaurant, menu
):
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)  # 6000
    with pytest.raises(BelowMinimum) as caught:
        await orders.place_order(restaurant.id, DINER)
    assert caught.value.short_paise == 20000 - 6000


async def test_the_minimum_can_be_waived_explicitly(orders, carts, restaurant, menu):
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    order = await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)
    assert order.subtotal_paise == 6000


async def test_two_diners_get_independent_orders(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu, DINER)
    await carts.add_item(restaurant.id, OTHER_DINER, menu["gulab_jamun"].id, 3)

    mine = await orders.place_order(restaurant.id, DINER)
    theirs = await orders.place_order(
        restaurant.id, OTHER_DINER, allow_below_minimum=True
    )
    assert mine.code != theirs.code
    assert mine.diner_wa_id == DINER and theirs.diner_wa_id == OTHER_DINER


# ------------------------------------------------------- THE core invariant
async def test_a_failed_outbox_write_leaves_no_order(
    orders, carts, db, restaurant, menu, monkeypatch
):
    """Order rows and the event are one atomic unit, or the design is a lie.

    If these can come apart, the system either loses events silently or
    announces orders that do not exist. Nothing else in this file matters if
    this test does not hold.
    """
    await _stock_cart(carts, restaurant, menu)
    # Capture ids BEFORE the failure. A rollback expires every instance in the
    # session, so touching `restaurant.id` afterwards would itself do IO and
    # raise MissingGreenlet — masking what we are actually asserting.
    restaurant_id = restaurant.id

    import app.orders.service as service_module

    def explode(*_args, **_kwargs):
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(service_module, "order_placed", explode)

    with pytest.raises(RuntimeError):
        await orders.place_order(restaurant_id, DINER)

    assert (await db.execute(select(func.count()).select_from(Order))).scalar() == 0
    assert (await db.execute(select(func.count()).select_from(OrderItem))).scalar() == 0
    assert (
        await db.execute(select(func.count()).select_from(OutboxEvent))
    ).scalar() == 0
    # And the cart survives, so the diner can simply try again.
    assert await carts.get_cart(restaurant_id, DINER) is not None


# ---------------------------------------------------------------- the events
async def test_placing_emits_one_pending_event(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    events = (await db.execute(select(OutboxEvent))).scalars().all()
    assert len(events) == 1
    event = events[0]
    assert event.event_type == EVENT_ORDER_PLACED
    assert event.status is OutboxStatus.pending
    assert event.aggregate_id == order.code
    assert event.restaurant_id == restaurant.id
    # Partition key is the restaurant, so its events stay ordered on the hub.
    assert event.partition_key == str(restaurant.id)


async def test_the_envelope_is_versioned_and_complete(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    event = (await db.execute(select(OutboxEvent))).scalars().one()

    envelope = event.envelope()
    assert set(envelope) == {
        "event_id", "event_type", "schema_version", "occurred_at",
        "restaurant_id", "aggregate_type", "aggregate_id", "payload",
    }
    assert envelope["schema_version"] == 1
    payload = envelope["payload"]
    assert payload["order_code"] == order.code
    assert payload["total_paise"] == 50100
    assert payload["item_count"] == 3
    assert len(payload["items"]) == 2
    # Money stays integer paise all the way onto the wire.
    for value in (payload["subtotal_paise"], payload["tax_paise"], payload["total_paise"]):
        assert isinstance(value, int) and not isinstance(value, bool)


async def test_every_event_id_is_unique(orders, carts, db, restaurant, menu):
    for diner in (DINER, OTHER_DINER):
        await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
        await orders.place_order(restaurant.id, diner, allow_below_minimum=True)

    ids = [e.event_id for e in (await db.execute(select(OutboxEvent))).scalars().all()]
    assert len(ids) == len(set(ids)) == 2


# ------------------------------------------------------------------ lifecycle
async def test_status_change_emits_both_states(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)
    events = (await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))).scalars().all()
    assert [e.event_type for e in events] == [
        EVENT_ORDER_PLACED,
        EVENT_ORDER_STATUS_CHANGED,
    ]
    assert events[1].payload["previous_status"] == "new"
    assert events[1].payload["status"] == "completed"


async def test_cancelling_emits_a_cancellation_event(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await orders.cancel(restaurant.id, order.code)
    events = (await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))).scalars().all()
    assert events[-1].event_type == EVENT_ORDER_CANCELLED


async def test_a_completed_order_cannot_be_cancelled(orders, carts, restaurant, menu):
    """Without a transition table, an out-of-order event rewrites history."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)

    with pytest.raises(InvalidTransition):
        await orders.cancel(restaurant.id, order.code)


async def test_setting_the_same_status_twice_is_idempotent(
    orders, carts, db, restaurant, menu
):
    """The console can double-tap without emitting two events."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)

    events = (await db.execute(select(OutboxEvent))).scalars().all()
    assert len(events) == 2  # placed + one status change


async def test_orders_are_tenant_scoped(orders, carts, restaurant, other_restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    with pytest.raises(OrderNotFound):
        await orders.get(other_restaurant.id, order.code)
    with pytest.raises(OrderNotFound):
        await orders.cancel(other_restaurant.id, order.code)
