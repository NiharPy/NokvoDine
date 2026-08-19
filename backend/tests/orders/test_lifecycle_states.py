"""The order lifecycle: which transitions exist, and which must never.

`_ALLOWED` is derived from `LIFECYCLE` rather than written out, so this file's
job is to pin the *rules* that derivation is supposed to express — and to catch
the class of bug that produced the console's "Reopen" button, which sent
`completed -> new` against a table that has always refused it. A UI offering a
transition the service rejects is a defect on both sides; the fix was to delete
the button and drive the board from `next_status()`, and the guard is here.
"""

from __future__ import annotations

import pytest

from app.models.order import (
    LIFECYCLE,
    STATUS_LABELS,
    OrderStatus,
    next_status,
)
from app.orders.service import _ALLOWED, _CANCELLABLE_FROM


def test_every_status_has_diner_facing_wording():
    """Also asserted at import; repeated so a failure names itself.

    A status with no label would reach a diner as a bare enum value like
    `out_for_delivery`, which is wire format, not English.
    """
    assert set(STATUS_LABELS) == set(OrderStatus)
    for status, label in STATUS_LABELS.items():
        assert label, f"{status.value} has no label"
        # The property is that no label reads as wire format. "cancelled" being
        # identical to its enum value is fine — that is simply the right English
        # word. "out_for_delivery" reaching a phone would not be.
        assert "_" not in label, f"{status.value} label is snake_case: {label!r}"


def test_cancelled_is_not_a_step_in_the_lifecycle():
    """It is an exit, not a stage. If it were in `LIFECYCLE`, "advance this
    order" could suggest cancelling it."""
    assert OrderStatus.cancelled not in LIFECYCLE
    assert LIFECYCLE == (
        OrderStatus.new,
        OrderStatus.preparing,
        OrderStatus.out_for_delivery,
        OrderStatus.completed,
    )


@pytest.mark.parametrize(
    "current,expected",
    [
        (OrderStatus.new, OrderStatus.preparing),
        (OrderStatus.preparing, OrderStatus.out_for_delivery),
        (OrderStatus.out_for_delivery, OrderStatus.completed),
        (OrderStatus.completed, None),
        (OrderStatus.cancelled, None),
    ],
)
def test_next_status_walks_forward_and_stops(current, expected):
    assert next_status(current) is expected


def test_the_console_can_only_offer_transitions_the_service_accepts():
    """The "Reopen" bug, as a rule.

    The board's advance action is `next_status()`. Every value it can produce
    must be in `_ALLOWED` for the state it came from, or the UI is again
    offering something the service will refuse.
    """
    for status in OrderStatus:
        nxt = next_status(status)
        if nxt is None:
            continue
        assert nxt in _ALLOWED[status], (
            f"the console would offer {status.value} -> {nxt.value}, "
            f"which the service refuses"
        )


def test_terminal_states_are_terminal():
    """Nothing leaves `completed` or `cancelled`.

    Reopening a completed order has no kitchen meaning, and would publish a
    `status_changed` moving backwards that no consumer expects.
    """
    assert _ALLOWED[OrderStatus.completed] == set()
    assert _ALLOWED[OrderStatus.cancelled] == set()


def test_forward_skips_are_allowed():
    """A kitchen that never touches `preparing` must still close in one tap.

    `new -> completed` was legal before these states existed; narrowing it would
    have been a console regression for no benefit.
    """
    assert OrderStatus.completed in _ALLOWED[OrderStatus.new]
    assert OrderStatus.out_for_delivery in _ALLOWED[OrderStatus.new]
    assert OrderStatus.completed in _ALLOWED[OrderStatus.preparing]


def test_no_transition_goes_backwards():
    """The property that makes the event stream trustworthy."""
    order = {status: index for index, status in enumerate(LIFECYCLE)}
    for source, targets in _ALLOWED.items():
        if source not in order:
            continue
        for target in targets:
            if target is OrderStatus.cancelled:
                continue  # an exit, not a position on the line
            assert order[target] > order[source], (
                f"{source.value} -> {target.value} moves backwards"
            )


def test_cancellation_is_unreachable_once_food_has_left_the_shop():
    """The business rule, decided 2026-08-18.

    An order out for delivery cannot be cancelled: telling a diner it is
    cancelled while it is in a bag on a bike is worse than telling them to call.
    """
    assert _CANCELLABLE_FROM == frozenset(
        {OrderStatus.new, OrderStatus.preparing}
    )
    assert OrderStatus.cancelled not in _ALLOWED[OrderStatus.out_for_delivery]
    assert OrderStatus.cancelled in _ALLOWED[OrderStatus.new]
    assert OrderStatus.cancelled in _ALLOWED[OrderStatus.preparing]


# ------------------------------------------------- the console's own path
#
# `PATCH /api/orders/{id}` is the ONLY way a restaurant moves an order, and it
# used to assign `order.status` directly: no transition check, and — more
# importantly — no outbox event. The entire Event Hubs path existed while no
# status change ever travelled it. These pin both halves of the fix.


async def test_the_console_path_emits_a_status_changed_event(db, restaurant, menu):
    """Found by reading, not by a failing test: nothing asserted that a console
    status change reached the outbox, so for as long as it did not, everything
    passed."""
    from sqlalchemy import select

    from app.api.orders import update_status
    from app.models.order import Order, OrderItem, OrderStatus
    from app.models.outbox import OutboxEvent
    from app.schemas.order import OrderStatusUpdate

    order = Order(
        restaurant_id=restaurant.id, code="ND900001", diner_wa_id="919000000099",
        status=OrderStatus.new, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600, is_demo=False,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)

    await update_status(
        order.id, OrderStatusUpdate(status=OrderStatus.preparing), db, restaurant.id
    )

    events = (
        await db.execute(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == "ND900001")
        )
    ).scalars().all()
    assert len(events) == 1, "a console status change emitted no event"
    assert events[0].event_type == "order.status_changed"
    assert events[0].payload.get("previous_status") == "new"
    assert events[0].payload.get("status") == "preparing"


async def test_the_console_path_refuses_an_illegal_transition(db, restaurant, menu):
    """A stale tab can still send `completed -> new`. It must be refused rather
    than silently applied — which is what used to happen."""
    from fastapi import HTTPException

    from app.api.orders import update_status
    from app.models.order import Order, OrderItem, OrderStatus
    from app.schemas.order import OrderStatusUpdate

    order = Order(
        restaurant_id=restaurant.id, code="ND900002", diner_wa_id="919000000099",
        status=OrderStatus.completed, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600, is_demo=False,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)

    with pytest.raises(HTTPException) as caught:
        await update_status(
            order.id, OrderStatusUpdate(status=OrderStatus.new), db, restaurant.id
        )
    assert caught.value.status_code == 409

    await db.refresh(order)
    assert order.status is OrderStatus.completed, "the order moved anyway"


# ------------------------------------------------------ rejection provenance
async def test_rejecting_without_a_reason_is_refused(db, restaurant, menu):
    """A rejection with no reason is the message that generates a phone call.
    Required at the API boundary so the console cannot quietly send one."""
    from fastapi import HTTPException

    from app.api.orders import update_status
    from app.models.order import Order, OrderItem, OrderStatus
    from app.schemas.order import OrderStatusUpdate

    order = Order(
        restaurant_id=restaurant.id, code="ND910001", diner_wa_id="919000000099",
        status=OrderStatus.new, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600, is_demo=False,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)

    with pytest.raises(HTTPException) as caught:
        await update_status(
            order.id, OrderStatusUpdate(status=OrderStatus.cancelled), db,
            restaurant.id,
        )
    assert caught.value.status_code == 422

    await db.refresh(order)
    assert order.status is OrderStatus.new


async def test_a_rejection_records_who_and_why_and_tells_the_diner(
    db, restaurant, menu
):
    from sqlalchemy import select

    from app.api.orders import update_status
    from app.models.notification import Notification, NotificationKind
    from app.models.order import (
        CancelledBy, Order, OrderItem, OrderStatus, RejectionReason,
    )
    from app.schemas.order import OrderStatusUpdate

    order = Order(
        restaurant_id=restaurant.id, code="ND910002", diner_wa_id="919000000099",
        status=OrderStatus.new, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600, is_demo=False,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)

    await update_status(
        order.id,
        OrderStatusUpdate(
            status=OrderStatus.cancelled, reason=RejectionReason.out_of_stock
        ),
        db,
        restaurant.id,
    )

    await db.refresh(order)
    assert order.status is OrderStatus.cancelled
    assert order.cancelled_by is CancelledBy.restaurant
    assert order.cancellation_reason == "out_of_stock"

    message = (
        await db.execute(
            select(Notification).where(
                Notification.order_code == "ND910002",
                Notification.kind == NotificationKind.order_cancelled,
            )
        )
    ).scalar_one()
    # The REASON has to reach the diner — that is the entire point of requiring
    # one. "Cancelled" on its own is what generates the phone call.
    assert "run out" in message.body
    assert "haven't been charged" in message.body


async def test_accepting_stamps_accepted_at_and_notifies(db, restaurant, menu):
    """`accepted_at` is what puts an order permanently out of the SLA sweeper's
    reach, so it must be set the moment the restaurant commits."""
    from sqlalchemy import select

    from app.api.orders import update_status
    from app.models.notification import Notification, NotificationKind
    from app.models.order import Order, OrderItem, OrderStatus
    from app.schemas.order import OrderStatusUpdate

    order = Order(
        restaurant_id=restaurant.id, code="ND910003", diner_wa_id="919000000099",
        status=OrderStatus.new, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600, is_demo=False,
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    assert order.accepted_at is None

    await update_status(
        order.id, OrderStatusUpdate(status=OrderStatus.preparing), db, restaurant.id
    )

    await db.refresh(order)
    assert order.accepted_at is not None

    message = (
        await db.execute(
            select(Notification).where(Notification.order_code == "ND910003")
        )
    ).scalar_one()
    assert message.kind is NotificationKind.order_preparing
    assert "cooking" in message.body
