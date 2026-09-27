"""The queued-batch CLI: `python -m app.payouts.batches`.

⚠️ EVERY TEST HERE IS ABOUT A TOOL THAT TOUCHES MONEY-ADJACENT ROWS ON
PRODUCTION. The two mistakes that matter are changing something while merely
looking, and freeing an order whose transfer may already be in flight.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest

from app.models.order import Order, OrderItem, OrderStatus
from app.models.payout import PayoutStatus
from app.orders.settlements import owed_by_restaurant
from app.payouts import batches, service

pytestmark = pytest.mark.asyncio

_seq = itertools.count(7000)


async def order(db, restaurant):
    n = next(_seq)
    now = datetime.now(UTC)
    row = Order(
        restaurant_id=restaurant.id, code=f"NB{n:06d}", diner_wa_id="919000000099",
        status=OrderStatus.preparing, subtotal_paise=40000, tax_paise=2000,
        delivery_paise=3900, service_paise=750, total_paise=46650, is_demo=False,
        payment_txnid=f"dk{n}-2609-bbbb", gateway_payment_id=f"cf{n}",
        paid_at=now, accepted_at=now,
    )
    row.items = [OrderItem(name="Biryani", price_paise=40000, qty=1)]
    db.add(row)
    await db.commit()
    return row


async def banked(db, restaurant):
    restaurant.bank_account_number = "123456789012"
    restaurant.bank_ifsc = "HDFC0000001"
    restaurant.bank_account_holder = "Test Kitchen"
    await db.commit()


async def test_report_changes_nothing(db, restaurant, capsys):
    """⚠️ THE DEFAULT VERB IS READ-ONLY, AND THAT IS THE WHOLE POINT OF TWO VERBS.
    Finding out what a tool would do must not be the same act as doing it."""
    await banked(db, restaurant)
    row = await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    assert await batches.report(db) == 0

    await db.refresh(payout)
    assert payout.status is PayoutStatus.queued
    out = capsys.readouterr().out
    # The order codes are named: this is what somebody reconciles against.
    assert row.code in out
    assert "₹459" in out


async def test_cancel_returns_the_orders_to_the_ledger(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    assert await batches.cancel(db) == 0

    await db.refresh(payout)
    assert payout.status is PayoutStatus.cancelled
    assert all(not item.live for item in payout.items)
    (owed,) = await owed_by_restaurant(db)
    assert owed["orders"] == 1


async def test_cancel_spares_a_batch_somebody_tried_to_send(db, restaurant, capsys):
    """⚠️ **THE ONE ROW THAT COULD COST A DOUBLE PAYMENT.** A queued batch with a
    `last_error` is `release()`'s "most dangerous case" — the call never landed
    and Cashfree may yet complete it. Freeing its orders lets a hand transfer pay
    them a second time."""
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)
    payout.last_error = "could not reach Cashfree Payouts"
    await db.commit()

    assert await batches.cancel(db) == 0

    await db.refresh(payout)
    assert payout.status is PayoutStatus.queued
    assert all(item.live for item in payout.items)
    out = capsys.readouterr().out
    assert "SKIPPED" in out
    # Said in the words of what to do about it, not as a status code.
    assert "in flight" in out


async def test_report_flags_the_attempted_batch_before_anybody_cancels(
    db, restaurant, capsys
):
    """The warning belongs in the report, so it is read rather than discovered."""
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)
    payout.last_error = "could not reach Cashfree Payouts"
    await db.commit()

    await batches.report(db)

    out = capsys.readouterr().out
    assert "RELEASE ATTEMPTED" in out
    assert "could not reach Cashfree Payouts" in out


async def test_nothing_queued_is_not_an_error(db, restaurant, capsys):
    """Both verbs are safe to run on a deployment that has never built a batch."""
    assert await batches.report(db) == 0
    assert await batches.cancel(db) == 0
    assert "No queued payout batches" in capsys.readouterr().out
