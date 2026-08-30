"""Applying a courier's status to a delivery row, once.

TWO CALLERS, ONE FUNCTION — the webhook and the reconciler poll. That is the
point: Uber retries a callback it did not get a fast 200 for, and the poll
exists because a webhook that never arrives must not strand an order, so the
same status arrives twice as a matter of course rather than as an edge case.

⚠️ IDEMPOTENCY IS BY RANK, NOT BY A SEEN-SET. A delivery has an order (nobody
picks food up before a driver is assigned), so "have I already applied this?"
is answerable from the row itself: a status that is not further along than the
one already recorded changes nothing. No dedupe table, no event ids, and a
webhook that arrives out of order — which is the normal way retries interleave
— cannot walk a delivered delivery back to `assigned`.

⚠️ THE ORDER IS NEVER COMPLETED FROM HERE. `app/models/order.py:72` derives
`COUNTED` — revenue, order counts, popularity — from `OrderStatus`, so a
courier saying "dropped off" would be writing the restaurant's books. Pickup
advances the order because the food demonstrably left the kitchen and that is
what `out_for_delivery` means; completion stays a human's word.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.delivery import TERMINAL, Delivery, DeliveryStatus
from app.models.order import Order, OrderStatus

log = logging.getLogger("nokvo.delivery.status")

#: How far along each status is. Terminal states share the top rank because
#: they are alternatives, not a sequence — `cancelled` is not "after"
#: `delivered`, and neither may follow the other.
RANK: dict[DeliveryStatus, int] = {
    DeliveryStatus.pending: 0,
    DeliveryStatus.quoted: 1,
    DeliveryStatus.booked: 2,
    DeliveryStatus.assigned: 3,
    DeliveryStatus.picked_up: 4,
    DeliveryStatus.delivered: 5,
    DeliveryStatus.cancelled: 5,
    DeliveryStatus.failed: 5,
}


def _now() -> datetime:
    return datetime.now(UTC)


async def apply_status(
    db: AsyncSession,
    delivery: Delivery,
    status: DeliveryStatus,
    *,
    booking=None,
    advance_order: bool = True,
) -> bool:
    """Move a delivery forward. Returns whether anything actually changed.

    `booking` is the provider's latest view, when there is one — a webhook
    carries a courier name and a tracking URL that a bare status does not, and
    those are refreshed even when the status itself has not moved.

    THE CALLER COMMITS — with one documented exception: a pickup advances the
    order through `set_status`, which commits, and that commit necessarily
    carries this row's changes with it. That is the right unit of work (the
    food left the kitchen and the order says so, together or not at all), and
    the caller's own commit afterwards is then a no-op.
    """
    changed = False

    if booking is not None:
        changed |= _refresh(delivery, booking)

    current = delivery.status
    if current in TERMINAL:
        # Nothing follows an ending. A retried "delivered" is not a second
        # delivery, and a late "assigned" after a cancellation is noise.
        if status is not current:
            log.info(
                "ignoring %s for delivery %s: already %s",
                status.value, delivery.id, current.value,
            )
        return changed

    if RANK[status] <= RANK[current]:
        return changed

    delivery.status = status
    changed = True

    if status is DeliveryStatus.delivered:
        delivery.delivered_at = _now()

    if status in TERMINAL:
        from app.delivery.dispatcher import _bump

        if delivery.provider is not None:
            await _bump(
                db,
                delivery.restaurant_id,
                delivery.provider,
                delivered=1 if status is DeliveryStatus.delivered else 0,
                cancelled=1 if status is DeliveryStatus.cancelled else 0,
                failed=1 if status is DeliveryStatus.failed else 0,
            )

    if advance_order and status is DeliveryStatus.picked_up:
        await _mark_out_for_delivery(db, delivery)

    log.info(
        "delivery %s: %s -> %s", delivery.id, current.value, status.value
    )
    return changed


def _refresh(delivery: Delivery, booking) -> bool:
    """Copy the provider's current detail onto the row.

    Only ever fills or corrects; a webhook that omits a field it sent earlier
    must not blank it, because the console reads these to tell a diner who is
    coming.
    """
    changed = False
    for attr, value in (
        ("external_id", booking.external_id),
        ("tracking_url", booking.tracking_url),
        ("courier_name", booking.courier_name),
        ("courier_phone", booking.courier_phone),
        ("pickup_eta", booking.pickup_eta),
        ("dropoff_eta", booking.dropoff_eta),
        ("booked_fee_paise", booking.fee_paise or None),
    ):
        if value and getattr(delivery, attr) != value:
            setattr(delivery, attr, value)
            changed = True
    return changed


async def _mark_out_for_delivery(db: AsyncSession, delivery: Delivery) -> None:
    """The food is physically on a bike. Say so — through the status router.

    ⚠️ NOT A DIRECT WRITE. `set_status` is the only status router
    (`app/orders/service.py:504`); writing `order.status` here would skip the
    outbox event, the diner's message and the transition table at once — which
    is exactly the shortcut `SLASweeper._auto_cancel` takes and the reason it
    is called out in README as the thing that will silently not fire.

    Forward only, and never to a terminal state. If the restaurant has already
    advanced the order itself, `set_status` returns early and nothing happens.
    """
    from app.orders.service import InvalidTransition, OrderService

    order = await db.get(Order, delivery.order_id)
    if order is None or order.status is not OrderStatus.preparing:
        # `new` means nobody accepted it (the dispatcher would not have booked
        # it), and anything later is already ahead of this news.
        return

    try:
        await OrderService(db).set_status(
            delivery.restaurant_id, order.code, OrderStatus.out_for_delivery
        )
    except InvalidTransition as exc:
        # The restaurant moved it first. A courier's news arriving late is not
        # an error worth failing a webhook over.
        log.info("could not advance %s on pickup: %s", order.code, exc)
