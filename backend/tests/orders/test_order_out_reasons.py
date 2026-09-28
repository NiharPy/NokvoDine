"""`OrderOut` must survive every string the platform writes to a cancelled order.

⚠️ **THE BUG THIS EXISTS FOR TOOK THE CONSOLE'S ORDER BOARD DOWN IN
PRODUCTION.** `orders.cancellation_reason` is a `String(200)`, and §171 exposed
it on `OrderOut` typed as `RejectionReason` — the five-value enum the console
picks from when a kitchen turns an order down. That is only ONE of the three
writers. The SLA sweeper writes sentences; `OrderService.cancel` takes an
arbitrary string. A single swept order then failed validation, and because the
board is ONE list response, every order that restaurant had went with it: 500.

⚠️ **AND 4279 TESTS PASSED, BECAUSE EVERY ONE OF THEM CANCELS THE WAY A CONSOLE
DOES.** The sweeper's own wording only ever existed in production data. So these
import the constants the sweeper actually writes rather than repeating them —
a reworded sentence changes the test's input, instead of quietly leaving the
hole uncovered again.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.order import CancelledBy, Order, OrderItem, OrderStatus
from app.orders.sla import SWEPT_UNACCEPTED, SWEPT_UNPAID
from app.schemas.order import OrderOut
from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio


async def _cancelled(db, restaurant, menu, *, by, reason, code):
    order = Order(
        restaurant_id=restaurant.id, code=code, diner_wa_id=DINER,
        status=OrderStatus.cancelled, subtotal_paise=34000, tax_paise=1700,
        delivery_paise=3900, total_paise=39600,
        cancelled_by=by, cancellation_reason=reason,
        created_at=datetime.now(UTC),
    )
    order.items = [
        OrderItem(menu_item_id=menu["chicken_biryani"].id, name="Chicken Biryani",
                  price_paise=34000, qty=1)
    ]
    db.add(order)
    await db.commit()

    # ⚠️ RELOADED THE WAY THE ENDPOINT LOADS IT, not `refresh`. `OrderOut` reads
    # `items`, `delivery` and `run`, and `app/api/orders.py:_get_owned_order`
    # eager-loads all three — a test that let them lazy-load would fail on
    # MissingGreenlet and prove nothing about the field under test.
    return (
        await db.execute(
            select(Order)
            .options(
                selectinload(Order.items),
                selectinload(Order.deliveries),
                selectinload(Order.runs),
            )
            .where(Order.id == order.id)
        )
    ).scalar_one()


@pytest.mark.parametrize(
    "reason",
    [
        # The sweeper's two, imported from the module that writes them.
        SWEPT_UNACCEPTED,
        SWEPT_UNPAID,
        # `OrderService.cancel(reason=...)` is a plain string and callers are
        # not confined to a vocabulary.
        "diner asked on the phone",
        # And the five the console picks from still have to work.
        "out_of_stock",
        "too_busy",
        "closing",
        "cannot_deliver",
        "other",
        # Nothing was written at all — a diner's own cancellation.
        None,
    ],
)
async def test_every_reason_the_platform_writes_serialises(
    db, restaurant, menu, reason
):
    """The whole bug, as one assertion per writer."""
    order = await _cancelled(
        db, restaurant, menu, by=CancelledBy.system, reason=reason,
        code=f"ND7100{abs(hash(str(reason))) % 100:02d}",
    )

    out = OrderOut.model_validate(order)

    assert out.cancellation_reason == reason


async def test_the_column_is_wider_than_the_enum(db, restaurant, menu):
    """⚠️ THE ASSERTION THAT STOPS SOMEBODY TIGHTENING IT BACK.

    If `cancellation_reason` is ever narrowed to `RejectionReason` again, this
    is what fails — and it fails naming the sweeper, which is the thing the
    narrower type forgets about.
    """
    field = OrderOut.model_fields["cancellation_reason"]

    assert field.annotation is not None
    order = await _cancelled(
        db, restaurant, menu, by=CancelledBy.system,
        reason=SWEPT_UNACCEPTED, code="ND710099",
    )

    assert OrderOut.model_validate(order).cancellation_reason == SWEPT_UNACCEPTED


async def test_every_cancelled_by_survives(db, restaurant, menu):
    """`cancelled_by` IS a real enum column, so this half was never at risk —
    pinned anyway, because the two fields were added together and a future
    reader should not have to work out which one was the dangerous one."""
    for index, who in enumerate(CancelledBy):
        order = await _cancelled(
            db, restaurant, menu, by=who, reason=None,
            code=f"ND71010{index}",
        )
        assert OrderOut.model_validate(order).cancelled_by is who
