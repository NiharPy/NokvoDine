"""Nobody is sent to carry an order the diner is collecting.

⚠️ **THIS PINS A BUG THAT WOULD HAVE SHIPPED, AND THE REASON IT WAS INVISIBLE IS
WORTH KEEPING.** `OrderService._queue_delivery` has refused an addressless order
since it was written — *"Two of the three placement paths never ask for an
address"* — so it was easy to believe takeaway was already handled. But that
guard lives in the COURIER hook, and `_queue_self_delivery` is documented as its
mutually exclusive twin: the check never propagated, and `runs.offer` inspected
the restaurant and the rider roster and never the order.

Since README §145 every restaurant is `self_delivery`, so the blast radius was
every kitchen on the platform: mark a takeaway order `ready` and a delivery link
lands on a rider's phone for food somebody is standing at the counter to collect.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.order import FulfilmentMode, OrderStatus
from app.models.self_delivery import DeliveryRun
from app.orders.service import OrderService
from app.self_delivery import runs

pytestmark = pytest.mark.asyncio


async def _runs(db, order) -> list[DeliveryRun]:
    return list(
        (
            await db.execute(
                select(DeliveryRun).where(DeliveryRun.order_id == order.id)
            )
        )
        .scalars()
        .all()
    )


async def test_a_takeaway_order_is_offered_to_nobody(
    db, self_delivering, rider, make_order
):
    """The guard itself, asked directly."""
    order = await make_order()
    order.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()

    assert await runs.offer(db, order) is None


async def test_marking_a_takeaway_order_ready_writes_no_run(
    db, self_delivering, rider, make_order
):
    """⚠️ THROUGH `set_status`, NOT `offer`, BECAUSE THAT IS WHERE THE KITCHEN
    TAPS. The hook fires on the transition into `ready`; a test that only called
    `offer` would still pass if somebody wired a second caller."""
    order = await make_order()
    order.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()

    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )

    assert await _runs(db, order) == []


async def test_a_delivery_order_at_the_same_kitchen_still_gets_a_rider(
    db, self_delivering, rider, make_order
):
    """⚠️ THE ASSERTION THAT STOPS THE FIX GOING TOO FAR. A guard that refused
    everything would pass the two tests above and break every real order."""
    order = await make_order()

    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )

    assert len(await _runs(db, order)) == 1


async def test_a_delivery_nobody_could_geocode_still_gets_a_rider(
    db, self_delivering, rider, make_order
):
    """⚠️ THE MODE, NOT THE ADDRESS, AND THIS IS WHY.

    `app/chat/places.py` insists a deployment with no Places key must keep
    taking orders, so a delivery order can reach `ready` with no coordinates at
    all. Reading "is this a collection" off a null address would strand that
    diner — food cooked, nobody sent, and the console showing nothing wrong.
    """
    order = await make_order(geocoded=False)

    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )

    assert len(await _runs(db, order)) == 1
