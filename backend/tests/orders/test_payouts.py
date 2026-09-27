"""Payout batches: money leaving NOKVO for a restaurant's bank.

⚠️ **EVERY TEST HERE IS ABOUT PAYING THE RIGHT AMOUNT, ONCE, TO SOMEBODY WHO
EARNED IT.** `test_settlements.py` guards the same two mistakes for the manual
transfer this replaces — paying for an order the restaurant never earned, and
paying the same order twice. Automation does not retire those questions, it
removes the human who would have noticed.

⚠️ AND THE THIRD MISTAKE, WHICH ONLY EXISTS NOW: an order that is neither
settled nor owed. `split_at` is stamped on SUCCESS, so a queued batch leaves its
orders unstamped, and `payout_items.live` is the only thing keeping them out of
the owed report in the meantime. Clear it on failure and they come back; forget
to and they are invisible forever.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.models.order import Order, OrderItem, OrderStatus
from app.models.payout import Payout, PayoutItem, PayoutStatus
from app.orders.settlements import owed_by_restaurant
from app.payouts import service

pytestmark = pytest.mark.asyncio

_seq = itertools.count(1)


async def order(db, restaurant, *, paid=True, accepted=True, refunded=False):
    n = next(_seq)
    now = datetime.now(UTC)
    row = Order(
        restaurant_id=restaurant.id, code=f"NP{n:06d}", diner_wa_id="919000000099",
        status=OrderStatus.preparing, subtotal_paise=40000, tax_paise=2000,
        delivery_paise=3900, service_paise=750, total_paise=46650, is_demo=False,
        paid_at=now if paid else None,
        accepted_at=now if accepted else None,
        refunded_at=now if refunded else None,
    )
    row.items = [OrderItem(name="Biryani", price_paise=40000, qty=1)]
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def banked(db, restaurant):
    restaurant.bank_account_holder = "Nihar's Biriyani"
    restaurant.bank_account_number = "000123456789"
    restaurant.bank_ifsc = "HDFC0001234"
    await db.commit()
    return restaurant


# ------------------------------------------------------------- building


async def test_a_batch_totals_the_orders_it_claims(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)
    await order(db, restaurant)

    (payout,) = await service.build_batches(db)

    assert payout.status is PayoutStatus.queued
    assert payout.order_count == 2
    # The share is the total minus NOKVO's fee, twice.
    assert payout.amount_paise == 45900 * 2
    assert sum(i.share_paise for i in payout.items) == payout.amount_paise


async def test_nothing_is_sent_by_building(db, restaurant):
    """⚠️ EVERY ROW LANDS `queued`, WHICH IS A PROPOSAL. The decision on this
    feature was that everything is automated except the moment money leaves."""
    await banked(db, restaurant)
    await order(db, restaurant)

    (payout,) = await service.build_batches(db)

    assert payout.released_at is None
    assert payout.paid_at is None
    assert payout.gateway_reference is None


async def test_a_restaurant_with_no_bank_details_is_skipped_not_failed(
    db, restaurant
):
    """⚠️ IT IS OWED THE MONEY EITHER WAY. What is missing is somewhere to send
    it, and a failed batch would imply an attempt nobody made."""
    await order(db, restaurant)

    assert await service.build_batches(db) == []
    # Still owed, and still visible to whoever chases the bank details.
    assert (await owed_by_restaurant(db))[0]["orders"] == 1


async def test_an_order_the_kitchen_never_accepted_is_never_in_a_batch(
    db, restaurant
):
    """The mistake Easy Split made impossible: that money is on its way back to
    the diner, not earned."""
    await banked(db, restaurant)
    await order(db, restaurant, accepted=False)

    assert await service.build_batches(db) == []


async def test_a_minimum_holds_a_small_balance_back(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)

    assert await service.build_batches(db, minimum_paise=100_000) == []
    assert await service.build_batches(db, minimum_paise=1) != []


# ------------------------------------------------- queued is not owed twice


async def test_a_queued_batch_does_not_hide_the_payable(db, restaurant):
    """⚠️ **THIS TEST ASSERTED THE OPPOSITE, AND THE REVERSAL IS THE FIX.**

    It used to require that a queued order left the owed report, on the
    reasoning that otherwise the Settler tab offers it and the next build queues
    it twice. That reasoning assumed somebody eventually RELEASES. With Cashfree
    Payouts unused, nobody ever does, and the measured consequence was that
    fifteen minutes after an order became owed it was invisible to the only
    screen showing the payable AND refused by `mark_settled` — not settled, not
    payable, not shown to anybody.

    A queued batch is a PROPOSAL. It must not hide a debt. The double-queue it
    was guarding against is now `build_batches`' job, asserted directly below.
    """
    await banked(db, restaurant)
    await order(db, restaurant)

    await service.build_batches(db)

    (row,) = await owed_by_restaurant(db)
    assert row["owed_paise"] == 45900


async def test_a_batch_somebody_already_tried_to_send_does_hide_it(
    db, restaurant
):
    """⚠️ **THE CASE THE REVERSAL ABOVE MUST NOT TAKE WITH IT.**

    `release()` calls this "the most dangerous case in this file": a
    `CashfreeError` with no status code means the call never landed, so the
    transfer MAY YET BE IN FLIGHT. The batch stays `queued` so the same
    `transfer_id` can be retried, and `last_error` is stamped on the way past.

    Those orders must stay hidden. Showing them would let somebody settle by
    hand while Cashfree completes the transfer anyway.
    """
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    payout.last_error = "could not reach Cashfree Payouts"
    await db.commit()

    assert payout.status is PayoutStatus.queued
    assert await owed_by_restaurant(db) == []


async def test_settling_by_hand_cancels_the_queued_batch(db, restaurant):
    """⚠️ A PROPOSAL TO PAY FOR ORDERS THAT WERE JUST PAID FOR IS A DOUBLE
    PAYMENT ONE CLICK AWAY. So the batch is voided as its orders are taken —
    `cancelled`, never `failed`: the gateway was never asked and nothing went
    wrong."""
    from app.orders.settlements import mark_settled

    await banked(db, restaurant)
    row = await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    result = await mark_settled(db, restaurant.id, [row.code])

    assert result["settled"] == 1
    await db.refresh(payout)
    assert payout.status is PayoutStatus.cancelled
    assert all(not item.live for item in payout.items)
    # And the debt is gone for the right reason, not because it was hidden.
    assert await owed_by_restaurant(db) == []


async def test_a_cancelled_batch_frees_the_order_for_a_later_build(
    db, restaurant
):
    """⚠️ CLEARING `live` IS WHAT MAKES THE UNIQUE INDEX USABLE AGAIN. Leaving it
    set would refuse every future batch for an order that is long settled."""
    from app.orders.settlements import mark_settled

    await banked(db, restaurant)
    first = await order(db, restaurant)
    await service.build_batches(db)
    await mark_settled(db, restaurant.id, [first.code])

    # A fresh order for the same restaurant still batches cleanly.
    await order(db, restaurant)
    built = await service.build_batches(db)
    assert len(built) == 1


async def test_a_hand_settlement_voids_the_whole_batch_not_part_of_it(
    db, restaurant
):
    """⚠️ **`amount_paise` IS FROZEN AT QUEUE TIME AND NEVER RECOMPUTED**, so a
    batch that loses one order to a hand transfer cannot be trimmed — its total
    would no longer equal its items, which `build_batches` calls a
    reconciliation nobody can finish. The proposal is thrown away whole and the
    orders it still held go back on the ledger for the next build."""
    from app.orders.settlements import mark_settled

    await banked(db, restaurant)
    one = await order(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)
    assert payout.order_count == 2

    await mark_settled(db, restaurant.id, [one.code])

    await db.refresh(payout)
    assert payout.status is PayoutStatus.cancelled
    # The untouched order is owed again, on its own.
    (row,) = await owed_by_restaurant(db)
    assert row["orders"] == 1
    assert row["owed_paise"] == 45900

    rebuilt = await service.build_batches(db)
    assert len(rebuilt) == 1
    assert rebuilt[0].order_count == 1
    assert rebuilt[0].amount_paise == 45900


async def test_building_twice_does_not_queue_an_order_twice(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)

    first = await service.build_batches(db)
    second = await service.build_batches(db)

    assert len(first) == 1
    assert second == []
    assert len((await db.execute(select(PayoutItem))).scalars().all()) == 1


# --------------------------------------------------------------- closing


async def test_paying_stamps_the_orders_it_covered(db, restaurant):
    await banked(db, restaurant)
    placed = await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    stamped = await service.mark_paid(db, payout)

    await db.refresh(placed)
    assert stamped == 1
    assert placed.split_at is not None
    assert payout.status is PayoutStatus.paid


async def test_a_redelivered_confirmation_settles_nothing_twice(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    assert await service.mark_paid(db, payout) == 1
    assert await service.mark_paid(db, payout) == 0


async def test_releasing_does_not_stamp_anything(db, restaurant):
    """⚠️ THE GATEWAY ACCEPTING IS NOT THE BANK PAYING. A transfer accepted and
    later rejected must not have marked anything settled."""
    await banked(db, restaurant)
    placed = await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    await service.mark_released(db, payout, reference="cf-transfer-1")

    await db.refresh(placed)
    assert payout.status is PayoutStatus.released
    assert placed.split_at is None


async def test_a_failed_batch_gives_the_orders_back(db, restaurant):
    """⚠️ THE STATE THAT ONLY EXISTS NOW: neither settled nor owed. Clearing
    `live` is what stops an order being invisible to everything forever."""
    await banked(db, restaurant)
    placed = await order(db, restaurant)
    (payout,) = await service.build_batches(db)

    await service.mark_failed(db, payout, "beneficiary rejected the account")

    await db.refresh(placed)
    assert payout.status is PayoutStatus.failed
    assert placed.split_at is None
    assert [row["orders"] for row in await owed_by_restaurant(db)] == [1]
    # And the evidence survives — "what was in the batch that failed" is the
    # first question anybody asks about one.
    assert len(payout.items) == 1
    assert payout.last_error.startswith("beneficiary rejected")


async def test_a_failed_batch_can_be_rebuilt(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)
    (first,) = await service.build_batches(db)
    await service.mark_failed(db, first, "gateway timeout")

    (second,) = await service.build_batches(db)

    assert second.id != first.id
    assert second.amount_paise == first.amount_paise
    # ⚠️ A SECOND TRANSFER ID, because it is a second attempt at the gateway.
    assert second.transfer_id != first.transfer_id


# ------------------------------------------------- the cost of "absorb it"


async def test_a_refund_after_a_payout_is_counted(db, restaurant):
    """⚠️ THE DECISION WAS TO ABSORB IT, WHICH MAKES IT UNCAPPED. The one thing
    it must not also be is invisible."""
    await banked(db, restaurant)
    placed = await order(db, restaurant)
    (payout,) = await service.build_batches(db)
    await service.mark_paid(db, payout)

    assert await service.refunded_after_payout(db) == {"orders": 0, "paise": 0}

    placed.refunded_at = datetime.now(UTC)
    await db.commit()

    assert await service.refunded_after_payout(db) == {"orders": 1, "paise": 45900}


async def test_a_refund_before_release_is_not_counted_as_absorbed(db, restaurant):
    """Nothing was paid, so nothing was lost — the batch simply fails or is
    never released."""
    await banked(db, restaurant)
    placed = await order(db, restaurant)
    await service.build_batches(db)

    placed.refunded_at = datetime.now(UTC)
    await db.commit()

    assert await service.refunded_after_payout(db) == {"orders": 0, "paise": 0}


async def test_transfer_ids_are_unique_across_a_dropped_database(db, restaurant):
    """⚠️ THE RANDOM SUFFIX IS NOT DECORATION — `txnid_for`'s reasoning. The id
    must be unique at the gateway forever, and Cashfree's refusal for a
    duplicate does not say that is what happened."""
    seen = {service.transfer_id_for(restaurant.id) for _ in range(200)}
    assert len(seen) == 200


# ------------------------------------------------- releasing and confirming
#
# ⚠️ THE GATEWAY IS STUBBED, AND THAT IS A LIMIT WORTH STATING. No NOKVO
# deployment has Cashfree Payouts credentials, so `app/payouts/cashfree.py` has
# never been called for real — these tests prove the LEDGER behaves, not that
# the contract is right. The client says the same about itself.


class Gateway:
    """Records what would have gone to Cashfree Payouts."""

    def __init__(self, *, status: str = "SUCCESS") -> None:
        self.beneficiaries: list[str] = []
        self.transfers: list[tuple[str, str, int]] = []
        self.status = status
        self.transfer_error: Exception | None = None

    def install(self, monkeypatch):
        from app.payouts import cashfree

        async def upsert_beneficiary(*, beneficiary_id, name, account_number, ifsc,
                                     email=None, phone=None):
            self.beneficiaries.append(beneficiary_id)
            return beneficiary_id

        async def transfer(*, transfer_id, beneficiary_id, amount_paise, remarks=""):
            if self.transfer_error is not None:
                raise self.transfer_error
            self.transfers.append((transfer_id, beneficiary_id, amount_paise))
            return {"cf_transfer_id": "cf-1", "status": "RECEIVED"}

        async def transfer_status(transfer_id):
            return {"status": self.status}

        monkeypatch.setattr(cashfree, "upsert_beneficiary", upsert_beneficiary)
        monkeypatch.setattr(cashfree, "transfer", transfer)
        monkeypatch.setattr(cashfree, "transfer_status", transfer_status)
        return self


@pytest.fixture
def enabled(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "payouts_enabled", True)


async def _queued(db, restaurant):
    await banked(db, restaurant)
    await order(db, restaurant)
    (payout,) = await service.build_batches(db)
    return payout


async def test_releasing_registers_a_destination_and_sends(
    db, restaurant, monkeypatch, enabled
):
    gateway = Gateway().install(monkeypatch)
    payout = await _queued(db, restaurant)

    await service.release(db, payout)

    assert gateway.beneficiaries == [service.beneficiary_id_for(restaurant.id)]
    assert gateway.transfers == [
        (payout.transfer_id, service.beneficiary_id_for(restaurant.id), 45900)
    ]
    assert payout.status is PayoutStatus.released
    assert payout.gateway_reference == "cf-1"


async def test_a_deployment_with_payouts_off_sends_nothing(
    db, restaurant, monkeypatch
):
    """⚠️ THE SWITCH IS CHECKED BEFORE THE RELEASE, NOT BEFORE THE BUILD. The
    queue is useful on its own and must not go dark."""
    from app.billing.cashfree import CashfreeError

    gateway = Gateway().install(monkeypatch)
    payout = await _queued(db, restaurant)

    with pytest.raises(CashfreeError):
        await service.release(db, payout)

    assert gateway.transfers == []
    assert payout.status is PayoutStatus.queued


async def test_an_unreachable_gateway_leaves_the_batch_queued(
    db, restaurant, monkeypatch, enabled
):
    """⚠️ **THE MOST DANGEROUS CASE IN THIS FILE.** No status means the call
    never landed, so a transfer may yet be in flight. Failing the batch there
    would return its orders to the owed pool and let a second batch pay them
    again."""
    from app.billing.cashfree import CashfreeError

    gateway = Gateway().install(monkeypatch)
    gateway.transfer_error = CashfreeError("could not reach Cashfree Payouts")
    payout = await _queued(db, restaurant)

    with pytest.raises(CashfreeError):
        await service.release(db, payout)

    assert payout.status is PayoutStatus.queued
    # And still nobody else's to claim.
    assert await owed_by_restaurant(db) == []


async def test_a_refusal_fails_the_batch_and_returns_the_orders(
    db, restaurant, monkeypatch, enabled
):
    """A 4xx means the data is wrong and will still be wrong in a minute —
    `CashfreeError.status_code`'s whole reason for existing."""
    from app.billing.cashfree import CashfreeError

    gateway = Gateway().install(monkeypatch)
    gateway.transfer_error = CashfreeError("beneficiary not found", status_code=404)
    payout = await _queued(db, restaurant)

    with pytest.raises(CashfreeError):
        await service.release(db, payout)

    assert payout.status is PayoutStatus.failed
    assert [r["orders"] for r in await owed_by_restaurant(db)] == [1]


async def test_a_released_batch_cannot_be_released_again(
    db, restaurant, monkeypatch, enabled
):
    from app.billing.cashfree import CashfreeError

    gateway = Gateway().install(monkeypatch)
    payout = await _queued(db, restaurant)
    await service.release(db, payout)

    with pytest.raises(CashfreeError):
        await service.release(db, payout)

    assert len(gateway.transfers) == 1


async def test_the_stored_beneficiary_is_not_re_derived(
    db, restaurant, monkeypatch, enabled
):
    """⚠️ A BENEFICIARY'S ACCOUNT CANNOT BE EDITED AT CASHFREE, so replacing
    bank details means a NEW id. Re-deriving would keep paying the old
    account."""
    gateway = Gateway().install(monkeypatch)
    restaurant.cashfree_beneficiary_id = "replaced_by_support"
    payout = await _queued(db, restaurant)

    await service.release(db, payout)

    assert gateway.beneficiaries == []
    assert gateway.transfers[0][1] == "replaced_by_support"


async def test_confirming_success_settles_the_orders(
    db, restaurant, monkeypatch, enabled
):
    Gateway(status="SUCCESS").install(monkeypatch)
    payout = await _queued(db, restaurant)
    await service.release(db, payout)

    assert await service.confirm(db, payout) is PayoutStatus.paid
    assert await owed_by_restaurant(db) == []


async def test_confirming_failure_gives_the_orders_back(
    db, restaurant, monkeypatch, enabled
):
    Gateway(status="FAILED").install(monkeypatch)
    payout = await _queued(db, restaurant)
    await service.release(db, payout)

    assert await service.confirm(db, payout) is PayoutStatus.failed
    assert [r["orders"] for r in await owed_by_restaurant(db)] == [1]


async def test_an_unrecognised_status_waits_rather_than_guessing(
    db, restaurant, monkeypatch, enabled
):
    """⚠️ NONE IS NOT FALSE. An in-flight transfer read as failed is how an
    order gets paid twice — the answer that costs a wait beats the one that
    costs a duplicate."""
    Gateway(status="PENDING_SOMETHING_NEW").install(monkeypatch)
    payout = await _queued(db, restaurant)
    await service.release(db, payout)

    assert await service.confirm(db, payout) is PayoutStatus.released
    assert await owed_by_restaurant(db) == []


async def test_the_loop_queues_and_confirms_but_never_sends(
    db, sessions, restaurant, monkeypatch, enabled
):
    """⚠️ THE BOUNDARY, ASSERTED. A loop that could release would be the
    decision on this feature quietly reversed."""
    from app.payouts.loop import PayoutBuilder

    gateway = Gateway(status="SUCCESS").install(monkeypatch)
    await banked(db, restaurant)
    await order(db, restaurant)

    builder = PayoutBuilder(sessions)
    first = await builder.drain_once()

    assert first == {"queued": 1, "confirmed": 0}
    assert gateway.transfers == [], "the loop sent money"

    # A person releases; the next tick closes it.
    (payout,) = await service.queued_for(db, restaurant.id)
    await service.release(db, payout)
    second = await builder.drain_once()

    assert second["confirmed"] == 1
