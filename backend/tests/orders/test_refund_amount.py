"""What a cancelled order gives back, and who pays the platform fee.

⚠️ **THE ONE MISTAKE EVERY TEST HERE GUARDS: charging somebody for a failure
that was not theirs.** The platform fee is retained so that place-and-cancel is
not free, which is an argument about a diner who changed their mind. It is not
an argument about a diner whose order the restaurant refused, or one nobody
looked at until the sweeper killed it — and `refundable_paise` is the only
place that distinction exists, so it is the only place it can be lost.

⚠️ AND THE SECOND: a figure that changes between attempts. `refund_id_for` is
deterministic and Cashfree is idempotent on it, so a retry that arrives at a
different amount is IGNORED rather than corrected — the difference being money
a diner never sees and no row records. The amount is therefore fixed on the
first attempt and spent thereafter, which `test_a_retry_asks_for_the_same
_amount` is the guard for.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest

from app.models.order import CancelledBy, Order, OrderItem, OrderStatus
from app.orders.payments import SERVICE_FEE_RETAINED_FROM, refundable_paise

pytestmark = pytest.mark.asyncio

_seq = itertools.count(1)

SERVICE = 750
TOTAL = 46650


#: A moment safely inside v3. Every test that is not about the boundary uses it,
#: so none of them silently depend on what today's date happens to be.
UNDER_V3 = SERVICE_FEE_RETAINED_FROM + timedelta(days=1)


def cancelled(
    by: CancelledBy,
    *,
    total: int = TOTAL,
    service: int = SERVICE,
    placed: datetime = UNDER_V3,
) -> Order:
    """A cancelled order, in memory. No database: `refundable_paise` is a pure
    function of the row and testing it through a session would only be testing
    the session."""
    return Order(
        restaurant_id=1, code=f"NR{next(_seq):06d}", diner_wa_id="919000000099",
        status=OrderStatus.cancelled, subtotal_paise=40000, tax_paise=2000,
        delivery_paise=3900, service_paise=service, total_paise=total,
        is_demo=False, paid_at=datetime.now(UTC), cancelled_by=by,
        created_at=placed,
    )


async def test_a_diner_who_changes_their_mind_pays_the_service_fee():
    assert refundable_paise(cancelled(CancelledBy.diner)) == TOTAL - SERVICE


async def test_a_restaurant_that_refuses_costs_the_diner_nothing():
    """The diner did nothing wrong. Billing them for a supply-side failure is a
    chargeback with a customer-service call attached."""
    assert refundable_paise(cancelled(CancelledBy.restaurant)) == TOTAL


async def test_an_order_nobody_looked_at_costs_the_diner_nothing():
    """The SLA sweeper firing means NOKVO or the kitchen let it rot. Retaining a
    fee for that would charge a diner for our own silence."""
    assert refundable_paise(cancelled(CancelledBy.system)) == TOTAL


async def test_the_fee_is_the_order_s_own_not_today_s():
    """`DELIVERY_PLATFORM_FEE_PAISE` is what a cart costs NOW. An order placed when the
    fee was ₹5 must retain ₹5 — what it actually charged."""
    order = cancelled(CancelledBy.diner, service=500)
    assert refundable_paise(order) == TOTAL - 500


async def test_a_refund_never_becomes_a_charge():
    """A total somehow below the fee must floor at zero rather than going
    negative and asking the gateway to take money on a cancellation."""
    assert refundable_paise(cancelled(CancelledBy.diner, total=500)) == 0


async def test_an_unattributed_cancellation_refunds_in_full():
    """`cancelled_by` NULL is an old row or a path that forgot to say. Both are
    reasons to give the money back, not to keep some of it."""
    order = cancelled(CancelledBy.diner)
    order.cancelled_by = None
    assert refundable_paise(order) == TOTAL


# ------------------------------------------------ the version that governs it
#
# ⚠️ **SECTION 15 OF THE TERMS IS A PROMISE, AND THESE ARE THE TESTS OF IT.**
# "The version in force when you placed an order is the version that governs
# it." v2 refunded the service charge on every pre-delivery cancellation; v3
# retains it when the diner cancels. An order placed under v2 and cancelled
# next week is still a v2 order, and refunding it short would be a breach of a
# document we published.
async def test_an_order_placed_under_v2_is_refunded_in_full():
    order = cancelled(
        CancelledBy.diner, placed=SERVICE_FEE_RETAINED_FROM - timedelta(seconds=1)
    )
    assert refundable_paise(order) == TOTAL


async def test_an_order_placed_the_instant_v3_begins_retains_the_fee():
    order = cancelled(CancelledBy.diner, placed=SERVICE_FEE_RETAINED_FROM)
    assert refundable_paise(order) == TOTAL - SERVICE


async def test_the_boundary_is_read_in_ist_not_utc():
    """The effective date is a date somebody in Hyderabad reads. Midnight UTC
    would retain the fee for five and a half hours on the 27th — on orders the
    published terms still covered."""
    from datetime import timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    late_on_the_27th = datetime(2026, 9, 27, 23, 59, tzinfo=ist)
    assert refundable_paise(cancelled(CancelledBy.diner, placed=late_on_the_27th)) == TOTAL
