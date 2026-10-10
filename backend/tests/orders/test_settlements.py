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


# ------------------------------------------------- the breakdown by mode (§212)


async def test_the_balance_splits_by_how_the_food_was_handed_over(
    db, restaurant
):
    """One row per mode, and the parts sum to the whole — which is what makes a
    breakdown checkable rather than decorative."""
    from app.models.order import FulfilmentMode

    delivered = await order(db, restaurant)
    delivered.fulfilment_mode = FulfilmentMode.delivery
    collected = await order(db, restaurant)
    collected.fulfilment_mode = FulfilmentMode.takeaway
    collected.service_paise = 500
    await db.commit()

    (row,) = await owed_by_restaurant(db)
    by_mode = {m["mode"]: m for m in row["by_mode"]}

    assert set(by_mode) == {"delivery", "takeaway"}
    assert by_mode["delivery"]["fee_paise"] == 750
    assert by_mode["takeaway"]["fee_paise"] == 500
    assert sum(m["orders"] for m in row["by_mode"]) == row["orders"]
    assert sum(m["fee_paise"] for m in row["by_mode"]) == row["fee_paise"]
    assert sum(m["owed_paise"] for m in row["by_mode"]) == row["owed_paise"]
    assert sum(m["gross_paise"] for m in row["by_mode"]) == row["gross_paise"]


async def test_dine_in_rounds_outnumber_their_fee_and_the_breakdown_shows_it(
    db, restaurant
):
    """⚠️ **ORDERS AND FEE ARE NOT PROPORTIONAL, AND THIS IS THE ROW THAT PROVES
    IT.** §190 charges ₹5 ONCE PER SITTING, so starters, mains and dessert are
    three rows and ₹5 — `test_a_second_round_is_charged_no_fee` asserts the
    second round carries zero at placement.

    Anybody reading this breakdown as "orders × the rate" would over-deduct a
    busy dining room several times a night, which is why `_FEE` sums the order's
    own frozen charge. The arithmetic is already right; this test is what stops
    somebody "fixing" it into a multiplication.
    """
    from app.models.order import FulfilmentMode

    first = await order(db, restaurant)
    first.fulfilment_mode = FulfilmentMode.dine_in
    first.service_paise = 500
    for _ in range(2):
        later = await order(db, restaurant)
        later.fulfilment_mode = FulfilmentMode.dine_in
        later.service_paise = 0  # the sitting already paid NOKVO
    await db.commit()

    (row,) = await owed_by_restaurant(db)
    (dine_in,) = row["by_mode"]

    assert dine_in["mode"] == "dine_in"
    assert dine_in["orders"] == 3
    assert dine_in["fee_paise"] == 500, "three rounds, one fee"
    # And the restaurant keeps the whole of rounds two and three.
    assert dine_in["owed_paise"] == dine_in["gross_paise"] - 500


async def test_a_mode_with_nothing_owed_is_absent_rather_than_zero(
    db, restaurant
):
    """An empty row per mode on every restaurant is three lines of noise on a
    ledger whose job is to be read."""
    from app.models.order import FulfilmentMode

    only = await order(db, restaurant)
    only.fulfilment_mode = FulfilmentMode.delivery
    await db.commit()

    (row,) = await owed_by_restaurant(db)

    assert [m["mode"] for m in row["by_mode"]] == ["delivery"]


async def test_the_breakdown_costs_no_query_per_restaurant(db, restaurant):
    """⚠️ `api/tables._occupancy`'S DISCIPLINE, ON A LEDGER: "a restaurant with
    forty tables would otherwise make the console page eighty round trips". A
    ledger with thirty restaurants must not cost thirty breakdowns."""
    from sqlalchemy import event

    from app.models.order import FulfilmentMode
    from app.models.restaurant import Restaurant as _Restaurant

    mine = await order(db, restaurant)
    mine.fulfilment_mode = FulfilmentMode.delivery
    for n in range(4):
        other = _Restaurant(slug=f"rest_mode_{n}", name=f"Kitchen {n}")
        db.add(other)
        await db.commit()
        await db.refresh(other)
        row = await order(db, other)
        row.fulfilment_mode = FulfilmentMode.delivery
    await db.commit()

    seen: list[str] = []

    def _count(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _count)
    try:
        rows = await owed_by_restaurant(db)
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(rows) == 5
    assert len(seen) == 2, seen  # the totals, and the breakdown


# ------------------------------------- who bore the fee, and where it goes (§218)
#
# ⚠️ **THE SUBTRACTION IS THE SAME EITHER WAY AND THE MEANING IS NOT.**
# `app/orders/service.py` writes `platform_fee_paise` into `service_paise`
# precisely so a kitchen-borne fee is not silently zero — without that, the
# ledger would deduct nothing and hand the restaurant the whole total. What
# differs is WHOSE money the deduction is, and these pin the report saying so.


async def _borne(db, restaurant, **over):
    """An order where the KITCHEN absorbed NOKVO's fee.

    The diner was charged nothing for it, so the fee is NOT inside
    `total_paise` — but `service_paise` still carries NOKVO's revenue.
    """
    row = await order(db, restaurant, **over)
    row.fee_borne_by_restaurant = True
    # The diner paid no fee, so the total is lower by exactly the fee.
    row.total_paise = 45900
    await db.commit()
    await db.refresh(row)
    return row


async def test_a_diner_paid_fee_is_inside_the_gross(db, restaurant):
    """The ordinary arrangement: NOKVO keeps what it collected on its own
    behalf, and the kitchen's own revenue is untouched."""
    await order(db, restaurant)
    (row,) = await owed_by_restaurant(db)

    assert row["fee_from_diner_paise"] == 750
    assert row["fee_borne_paise"] == 0
    # Inside the gross: the diner handed over the fee along with the food.
    assert row["gross_paise"] == 46650
    assert row["owed_paise"] == 45900


async def test_a_kitchen_borne_fee_comes_out_of_the_kitchens_own_takings(
    db, restaurant
):
    """⚠️ **AND THE DEDUCTION STILL HAPPENS, WHICH IS THE BUG THIS GUARDS.**
    `service_paise` carries NOKVO's revenue even though the diner paid none, so
    the share is the total MINUS a fee that was never added to it. Had
    `service_paise` been written from the diner's charge, this would read
    `owed == gross` and NOKVO would have given its fee away with no symptom.
    """
    await _borne(db, restaurant)
    (row,) = await owed_by_restaurant(db)

    assert row["fee_borne_paise"] == 750
    assert row["fee_from_diner_paise"] == 0
    # NOT inside the gross — the diner was never charged it.
    assert row["gross_paise"] == 45900
    assert row["owed_paise"] == 45150


async def test_the_split_sums_to_the_fee_whichever_way_it_was_borne(
    db, restaurant
):
    """⚠️ **ONE BATCH CAN HOLD BOTH, AND READING THE RESTAURANT'S SWITCH WOULD
    GET IT WRONG.** `orders.fee_borne_by_restaurant` is frozen at placement, so
    an owner who flips it mid-week leaves exactly this: two orders, two
    arrangements, one payable. A ledger keyed on the restaurant's CURRENT flag
    would relabel whichever half no longer matches — restating a bill somebody
    may already have been paid for.
    """
    await order(db, restaurant)
    await _borne(db, restaurant)
    (row,) = await owed_by_restaurant(db)

    assert row["orders"] == 2
    # The halves add up to the whole, which is what makes them checkable.
    assert row["fee_borne_paise"] + row["fee_from_diner_paise"] == row["fee_paise"]
    assert row["fee_paise"] == 1500
    # And the classic formula still holds across the mixture.
    assert row["owed_paise"] == row["gross_paise"] - row["fee_paise"]


async def test_the_ledger_carries_the_account_the_money_goes_to(db, restaurant):
    """⚠️ AN AMOUNT WITH NO ACCOUNT MEANS MATCHING TWO SCREENS BY NAME, which is
    how money reaches the wrong kitchen."""
    restaurant.bank_account_holder = "Spice Route Foods LLP"
    restaurant.bank_account_number = "000123456789"
    restaurant.bank_ifsc = "YESB0000262"
    await db.commit()
    await order(db, restaurant)

    (row,) = await owed_by_restaurant(db)

    assert row["bank_account_holder"] == "Spice Route Foods LLP"
    assert row["bank_account_number"] == "000123456789"
    assert row["bank_ifsc"] == "YESB0000262"


async def test_a_restaurant_with_no_account_still_appears_on_the_ledger(
    db, restaurant
):
    """⚠️ **OWED IS OWED, BANK DETAILS OR NOT.** Hiding the row would make the
    debt invisible — `settlements.py` calls an unseen payable "the same as no
    report" — and the missing account is the very thing somebody has to chase.
    The screen flags it; the query does not filter on it.
    """
    await order(db, restaurant)

    (row,) = await owed_by_restaurant(db)

    assert row["bank_account_number"] is None
    assert row["owed_paise"] == 45900


async def test_every_field_the_api_sends_is_one_the_report_produces(
    db, restaurant
):
    """⚠️ **THE SCHEMA'S DEFAULTS MAKE A TYPO SILENT, WHICH IS WHY THIS EXISTS.**

    `api/ultra.SettlementRow` gives the §218 fields defaults — `0` for the fee
    split, `None` for the bank columns — so that a deployment mid-upgrade does
    not 500. The cost is that a key this report spells differently from the
    schema does not raise: it serialises the default, and the Settler tab shows
    ₹0 borne, no account, and nothing anywhere says why.

    So the model is built from the real dict and every §218 field is asserted to
    have come FROM it rather than from its own default.
    """
    from app.api.ultra import SettlementRow

    restaurant.bank_account_holder = "Spice Route Foods LLP"
    restaurant.bank_account_number = "000123456789"
    restaurant.bank_ifsc = "YESB0000262"
    await db.commit()
    await order(db, restaurant)
    await _borne(db, restaurant)

    (payload,) = await owed_by_restaurant(db)
    row = SettlementRow(**payload)

    assert row.bank_account_holder == "Spice Route Foods LLP"
    assert row.bank_account_number == "000123456789"
    assert row.bank_ifsc == "YESB0000262"
    assert row.fee_borne_paise == 750
    assert row.fee_from_diner_paise == 750
    # And the formula the screen prints is the one the model carries.
    assert row.owed_paise == row.gross_paise - row.fee_paise
