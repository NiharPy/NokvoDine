"""What NOKVO owes each restaurant while Cashfree is not doing the splitting.

⚠️ EVERY TEST HERE IS ABOUT PAYING THE RIGHT AMOUNT TO THE RIGHT PERSON ONCE.
Easy Split made these questions Cashfree's problem; without it they are a
human's, and a human reads a number off a screen and types it into a bank. The
two mistakes that matter are paying for an order the restaurant never earned,
and paying the same order twice.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest

from app.models.order import CancelledBy, Order, OrderItem, OrderStatus
from app.orders.settlements import mark_settled, owed_by_restaurant, owed_orders

pytestmark = pytest.mark.asyncio

_seq = itertools.count(1)


async def order(db, restaurant, *, paid=True, accepted=True,
                status=OrderStatus.preparing, refunded=False, split=False):
    n = next(_seq)
    now = datetime.now(UTC)
    row = Order(
        restaurant_id=restaurant.id, code=f"NS{n:06d}", diner_wa_id="919000000099",
        status=status, subtotal_paise=40000, tax_paise=2000, delivery_paise=3900,
        service_paise=750, total_paise=46650, is_demo=False,
        payment_txnid=f"dk{n}-2609-aaaa", gateway_payment_id=f"cf{n}",
        paid_at=now if paid else None,
        accepted_at=now if accepted else None,
        refunded_at=now if refunded else None,
        split_at=now if split else None,
    )
    row.items = [OrderItem(name="Biryani", price_paise=40000, qty=1)]
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ------------------------------------------------------- what counts as owed


async def test_the_share_is_the_total_minus_nokvos_fee(db, restaurant):
    await order(db, restaurant)
    (row,) = await owed_by_restaurant(db)
    # ⚠️ THE SAME SUBTRACTION `payments.restaurant_share_paise` DOES. If the
    # report and the split ever disagree, the report is the one a human acts on.
    assert row["owed_paise"] == 45900
    assert row["orders"] == 1
    assert row["restaurant_id"] == restaurant.id


async def test_the_ledger_carries_the_arithmetic_and_not_only_its_answer(
    db, restaurant
):
    """⚠️ GROSS AND FEE, BECAUSE THE SETTLER TAB IS READ AND NOT TRUSTED.

    A screen showing the net alone cannot answer a restaurant asking why the
    orders say one number and the transfer was another. The three figures must
    also agree with each other, which is what makes the row reconcilable.
    """
    await order(db, restaurant)
    (row,) = await owed_by_restaurant(db)
    assert row["gross_paise"] == 46650
    assert row["fee_paise"] == 750
    assert row["gross_paise"] - row["fee_paise"] == row["owed_paise"]


async def test_the_fee_is_the_orders_own_and_never_the_constant(db, restaurant):
    """⚠️ AN ORDER THAT TOOK NO CHARGE MUST NOT SHOW ONE DEDUCTED.

    `settlements._FEE` reads the row rather than `DELIVERY_PLATFORM_FEE_PAISE`, the
    same rule `payments.refundable_paise` follows. Multiplying the order count
    by today's constant would make the ledger's own columns disagree, and the
    net — which is what somebody types into a bank — is the one that would be
    wrong.
    """
    free = await order(db, restaurant)
    free.service_paise = 0
    free.total_paise = 45900
    await db.commit()

    (row,) = await owed_by_restaurant(db)
    assert row["fee_paise"] == 0
    assert row["owed_paise"] == 45900


async def test_an_order_the_kitchen_never_accepted_is_not_owed(db, restaurant):
    """⚠️ THE MISTAKE EASY SPLIT MADE IMPOSSIBLE AND THIS MAKES EASY.

    A paid order nobody accepted is money on its way back to the diner — the
    SLA sweeper will cancel and refund it. Paying a restaurant for it is paying
    for food that was never cooked.
    """
    await order(db, restaurant, accepted=False, status=OrderStatus.new)
    assert await owed_by_restaurant(db) == []


async def test_an_unpaid_order_is_not_owed(db, restaurant):
    await order(db, restaurant, paid=False)
    assert await owed_by_restaurant(db) == []


async def test_a_refunded_order_is_not_owed(db, restaurant):
    await order(db, restaurant, refunded=True, status=OrderStatus.cancelled)
    assert await owed_by_restaurant(db) == []


async def test_a_cancelled_order_is_not_owed_even_if_it_was_accepted(
    db, restaurant
):
    """A kitchen that accepted and then cancelled has not earned the money."""
    row = await order(db, restaurant, status=OrderStatus.cancelled)
    row.cancelled_by = CancelledBy.restaurant
    await db.commit()
    assert await owed_by_restaurant(db) == []


async def test_an_already_split_order_is_not_owed(db, restaurant):
    """`split_at` means settled, whoever settled it — Cashfree or a human."""
    await order(db, restaurant, split=True)
    assert await owed_by_restaurant(db) == []


async def test_a_completed_order_is_still_owed(db, restaurant):
    """Delivered is the commonest state of an unsettled order, not an excluded one."""
    await order(db, restaurant, status=OrderStatus.completed)
    (row,) = await owed_by_restaurant(db)
    assert row["orders"] == 1


async def test_balances_accumulate_across_orders(db, restaurant):
    for _ in range(3):
        await order(db, restaurant)
    (row,) = await owed_by_restaurant(db)
    assert row["orders"] == 3
    assert row["owed_paise"] == 45900 * 3
    assert row["gross_paise"] == 46650 * 3
    assert row["fee_paise"] == 750 * 3


# --------------------------------------------------------------- settling


async def test_settling_named_orders_clears_exactly_those(db, restaurant):
    a = await order(db, restaurant)
    b = await order(db, restaurant)

    result = await mark_settled(db, restaurant.id, [a.code])

    assert result["settled"] == 1
    assert result["settled_paise"] == 45900
    remaining = {o.code for o in await owed_orders(db, restaurant.id)}
    assert remaining == {b.code}


async def test_settling_twice_does_not_pay_twice(db, restaurant):
    """⚠️ A DOUBLE-PASTE MUST NOT BE A SECOND BANK TRANSFER."""
    a = await order(db, restaurant)

    first = await mark_settled(db, restaurant.id, [a.code])
    second = await mark_settled(db, restaurant.id, [a.code])

    assert first["settled"] == 1
    assert second["settled"] == 0
    assert second["settled_paise"] == 0
    assert second["skipped"] == [a.code]


async def test_settling_an_order_that_was_never_owed_is_reported_not_stamped(
    db, restaurant
):
    unpaid = await order(db, restaurant, paid=False)

    result = await mark_settled(db, restaurant.id, [unpaid.code, "NOPE"])

    assert result["settled"] == 0
    assert sorted(result["skipped"]) == sorted([unpaid.code, "NOPE"])
    await db.refresh(unpaid)
    assert unpaid.split_at is None


async def test_one_restaurants_codes_cannot_settle_anothers(
    db, restaurant, other_restaurant
):
    """⚠️ THE REPORT IS PER RESTAURANT AND SO IS THE TRANSFER."""
    theirs = await order(db, other_restaurant)

    result = await mark_settled(db, restaurant.id, [theirs.code])

    assert result["settled"] == 0
    await db.refresh(theirs)
    assert theirs.split_at is None


async def test_settling_nothing_is_not_an_error(db, restaurant):
    assert await mark_settled(db, restaurant.id, []) == {
        "settled": 0, "settled_paise": 0, "skipped": [],
    }


# ------------------------------------------------- the flag that turns it on


def test_splitting_on_means_the_ledger_stays_empty(monkeypatch, restaurant):
    """⚠️ THE STOPGAP DISAPPEARS BY CONFIGURATION, NOT BY DELETION.

    With Easy Split enabled, Cashfree stamps `split_at` and nothing is ever
    owed — so this whole surface is permanently empty and needs no unpicking.
    """
    from app.core.config import settings
    from app.orders import payments

    monkeypatch.setattr(settings, "diner_payments_enabled", True)
    monkeypatch.setattr(settings, "ordering_pilot_restaurant_ids", [])

    # Splitting ON: a vendor is required before a diner can be charged.
    monkeypatch.setattr(settings, "diner_payments_split_enabled", True)
    restaurant.cashfree_vendor_id = None
    assert payments.enabled(restaurant) is False

    # Splitting OFF: no vendor needed — the ledger carries the debt instead.
    monkeypatch.setattr(settings, "diner_payments_split_enabled", False)
    assert payments.enabled(restaurant) is True
