"""The SLA sweeper — and specifically, what it must never do.

Auto-cancel was chosen over escalation. That makes this the most dangerous code
in the order engine: a loop that destroys real orders on a timer. The tests
below are weighted accordingly — most of them assert that something did NOT
happen.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.notification import Notification, NotificationKind
from app.models.order import CancelledBy, Order, OrderItem, OrderStatus
from app.models.outbox import OutboxEvent
from app.orders.sla import SLASweeper
from tests.cart.conftest import DINER


async def _order(db, restaurant, menu, *, status=OrderStatus.new, age_minutes=0,
                 accepted=False, code="ND700001", demo=False):
    now = datetime.now(UTC)
    order = Order(
        restaurant_id=restaurant.id, code=code, diner_wa_id=DINER, status=status,
        subtotal_paise=34000, tax_paise=1700, delivery_paise=3900,
        total_paise=39600, is_demo=demo,
        created_at=now - timedelta(minutes=age_minutes),
        accepted_at=(now - timedelta(minutes=age_minutes)) if accepted else None,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


async def _notifications(db, kind=None):
    stmt = select(Notification)
    if kind is not None:
        stmt = stmt.where(Notification.kind == kind)
    return (await db.execute(stmt)).scalars().all()


# ------------------------------------------------------- what it must not do
@pytest.mark.parametrize(
    "status",
    [OrderStatus.preparing, OrderStatus.out_for_delivery,
     OrderStatus.completed, OrderStatus.cancelled],
)
async def test_it_can_only_ever_touch_an_order_at_new(
    db, sessions, restaurant, menu, status
):
    """GUARD 1, the load-bearing one.

    Anything past `new` represents a commitment — the kitchen has started, the
    food has left, or it is already over. A timer must not be able to reach any
    of it.
    """
    order = await _order(db, restaurant, menu, status=status, age_minutes=10_000)

    await SLASweeper(sessions).sweep_once()

    db.expire_all()
    await db.refresh(order)
    assert order.status is status, f"the sweeper changed a {status.value} order"


async def test_an_accepted_order_is_unreachable_even_at_new(
    db, sessions, restaurant, menu
):
    """`accepted_at IS NULL` is checked as well as the status.

    An order the restaurant acknowledged and then left at `new` is still their
    commitment. Status alone would be a weaker guard than the pair.
    """
    order = await _order(
        db, restaurant, menu, age_minutes=10_000, accepted=True
    )

    await SLASweeper(sessions).sweep_once()

    db.expire_all()
    await db.refresh(order)
    assert order.status is OrderStatus.new


async def test_a_fresh_order_is_left_alone(db, sessions, restaurant, menu):
    order = await _order(db, restaurant, menu, age_minutes=1)
    result = await SLASweeper(sessions).sweep_once()
    assert result == {"warned": 0, "cancelled": 0, "stuck": 0, "expired": 0}
    await db.refresh(order)
    assert order.status is OrderStatus.new


async def test_demo_orders_are_ignored(db, sessions, restaurant, menu):
    """Seeded demo rows are not real orders and must not generate real
    messages to anybody."""
    order = await _order(db, restaurant, menu, age_minutes=10_000, demo=True)
    await SLASweeper(sessions).sweep_once()
    await db.refresh(order)
    assert order.status is OrderStatus.new
    assert await _notifications(db) == []


# ----------------------------------------------------------- warn, then cancel
async def test_half_time_warns_without_cancelling(db, sessions, restaurant, menu):
    """GUARD 3. The warning is mandatory, not optional — an order vanishing on a
    timer with no prior word turns a delay into a complaint."""
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    order = await _order(db, restaurant, menu, age_minutes=12)

    result = await SLASweeper(sessions).sweep_once()
    assert result["warned"] == 1
    assert result["cancelled"] == 0

    await db.refresh(order)
    assert order.status is OrderStatus.new
    assert order.sla_warned_at is not None

    warnings = await _notifications(db, NotificationKind.order_slow)
    assert len(warnings) == 1
    assert order.code in warnings[0].body


async def test_the_warning_is_sent_exactly_once(db, sessions, restaurant, menu):
    """The sweeper ticks every 60s. Without `sla_warned_at` the diner would be
    told their order is late once a minute until it cancelled."""
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    await _order(db, restaurant, menu, age_minutes=12)

    sweeper = SLASweeper(sessions)
    for _ in range(4):
        await sweeper.sweep_once()

    assert len(await _notifications(db, NotificationKind.order_slow)) == 1


async def test_breaching_the_sla_auto_cancels_with_a_reason(
    db, sessions, restaurant, menu
):
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    order = await _order(db, restaurant, menu, age_minutes=25)

    result = await SLASweeper(sessions).sweep_once()
    assert result["cancelled"] == 1

    await db.refresh(order)
    assert order.status is OrderStatus.cancelled
    assert order.cancelled_by is CancelledBy.system
    assert "did not respond" in (order.cancellation_reason or "")


async def test_an_auto_cancel_tells_the_diner_why(db, sessions, restaurant, menu):
    """"Your order was cancelled" alone generates a phone call."""
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    await _order(db, restaurant, menu, age_minutes=25)

    await SLASweeper(sessions).sweep_once()

    messages = await _notifications(db, NotificationKind.order_cancelled)
    assert len(messages) == 1
    assert "haven't been charged" in messages[0].body
    assert "didn't confirm" in messages[0].body


async def test_an_auto_cancel_emits_an_event(db, sessions, restaurant, menu):
    """It must look identical downstream to any other cancellation — a consumer
    should not have to know which code path ended the order."""
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    order = await _order(db, restaurant, menu, age_minutes=25)

    await SLASweeper(sessions).sweep_once()

    events = (
        await db.execute(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == order.code)
        )
    ).scalars().all()
    assert [e.event_type for e in events] == ["order.cancelled"]


async def test_the_sla_is_per_restaurant(db, sessions, restaurant, menu):
    """GUARD 2. A slow kitchen must be able to raise its own timer rather than
    be told what its service level is."""
    restaurant.acceptance_sla_minutes = 120
    await db.commit()
    order = await _order(db, restaurant, menu, age_minutes=30)

    result = await SLASweeper(sessions).sweep_once()
    assert result["cancelled"] == 0

    await db.refresh(order)
    assert order.status is OrderStatus.new


async def test_a_cancelled_order_is_not_cancelled_again(db, sessions, restaurant, menu):
    restaurant.acceptance_sla_minutes = 20
    await db.commit()
    await _order(db, restaurant, menu, age_minutes=25)

    sweeper = SLASweeper(sessions)
    assert (await sweeper.sweep_once())["cancelled"] == 1
    assert (await sweeper.sweep_once())["cancelled"] == 0
    assert len(await _notifications(db, NotificationKind.order_cancelled)) == 1


# --------------------------------------------------------------------- stuck
async def test_a_stuck_order_is_counted_and_never_touched(
    db, sessions, restaurant, menu
):
    """The kitchen has committed to real food. Only a human can decide what
    happened to it — the sweeper's entire job here is to make the number
    visible."""
    order = await _order(
        db, restaurant, menu, status=OrderStatus.preparing,
        age_minutes=restaurant.prep_time_minutes * 10, accepted=True,
    )

    result = await SLASweeper(sessions).sweep_once()
    assert result["stuck"] == 1

    await db.refresh(order)
    assert order.status is OrderStatus.preparing
    assert await _notifications(db) == []
