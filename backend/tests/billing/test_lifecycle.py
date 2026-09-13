"""One billing cycle, all the way through the runner.

⚠️ EVERY OTHER BILLING TEST EXERCISES ONE PASS. This drives the chain —
schedule → notify → debit → captured — because the passes hand rows to each
other through STATUS, and a chain can be broken in ways no single link shows:
a status one pass writes and the next does not select, a claim that strands a
row, a date that never becomes due. Nothing in `test_reconciler`-style unit
tests would notice.

PayU is stubbed at the module boundary, so the real `BillingReconciler` code
runs — the same discipline `tests/api/conftest.py` uses with `MockTransport`,
one level up because these are `postservice.php` commands rather than HTTP
shapes worth rebuilding.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.billing import payu, schedule, service
from app.billing.reconciler import BillingReconciler
from app.models import (
    ChargeStatus,
    MandateInstrument,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)


@pytest.fixture
def payu_stub(monkeypatch):
    """PayU, answering happily and recording what it was asked."""
    calls = {"pre_debit": [], "si_transaction": [], "verify_payment": []}

    async def pre_debit(**kw):
        calls["pre_debit"].append(kw)
        return {"status": 1, "approvedStatus": "approved"}

    async def si_transaction(**kw):
        calls["si_transaction"].append(kw)
        return {"status": "captured", "payuid": f"payu-{len(calls['si_transaction'])}"}

    async def verify_payment(txnid):
        calls["verify_payment"].append(txnid)
        return {"transaction_details": {txnid: {"status": "Not Found"}}}

    monkeypatch.setattr(payu, "configured", lambda: True)
    monkeypatch.setattr(payu, "pre_debit", pre_debit)
    monkeypatch.setattr(payu, "si_transaction", si_transaction)
    monkeypatch.setattr(payu, "verify_payment", verify_payment)
    return calls


async def _active(db, restaurant, *, months=12, instrument=MandateInstrument.upi):
    """A subscription that has completed consent — cycle 1 already collected."""
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code="growth_12" if months == 12 else "basic_1",
        term_months=months,
        status=SubscriptionStatus.pending_mandate,
        mandate_txnid="nk1-consent",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    await service.apply_response(
        db,
        {
            "txnid": "nk1-consent",
            "status": "success",
            "mihpayid": "mandate-4039",
            "amount": "7500.00",
            "mode": {"upi": "UPI", "card": "CC", "netbanking": "NB"}[instrument.value],
            "payment_source": "sist",
        },
    )
    await db.refresh(row)
    return row


async def _charges(db, subscription_id):
    return (
        await db.scalars(
            select(SubscriptionCharge)
            .where(SubscriptionCharge.subscription_id == subscription_id)
            .order_by(SubscriptionCharge.cycle_index, SubscriptionCharge.attempt_no)
        )
    ).all()


# ------------------------------------------------------------ consent leaves


async def test_consent_collects_cycle_one_and_schedules_cycle_two(
    db, restaurant, sessions, payu_stub
):
    row = await _active(db, restaurant)

    assert row.status is SubscriptionStatus.active
    assert row.charges_collected == 1
    assert row.mandate_id == "mandate-4039"
    charges = await _charges(db, row.id)
    assert [c.cycle_index for c in charges] == [1]
    assert charges[0].status is ChargeStatus.captured
    # ⚠️ Cycle 2 is a MONTH out, not today — the consent transaction is cycle 1.
    assert row.next_debit_on == schedule.add_months(datetime.now(UTC).date(), 1)


# ------------------------------------------------------------ the full chain


async def test_a_cycle_walks_schedule_notify_debit_captured(
    db, restaurant, sessions, payu_stub
):
    """⚠️ THE CHAIN. Each pass must select what the previous one wrote."""
    row = await _active(db, restaurant)
    runner = BillingReconciler(sessions)

    # Bring cycle 2 into range: due in three days.
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    # 1. schedule
    counts = await runner.drain_once()
    assert counts["scheduled"] == 1, counts
    charges = await _charges(db, row.id)
    cycle2 = [c for c in charges if c.cycle_index == 2]
    assert len(cycle2) == 1
    assert cycle2[0].status is ChargeStatus.notified, (
        "the same tick should have notified it — `_notify_due` runs after "
        "`_schedule_due` and the row is inside the window"
    )
    assert payu_stub["pre_debit"], "pre_debit was never called"

    # 2. the debit is refused until the notice has aged 48 hours
    charge = cycle2[0]
    await db.refresh(charge)
    charge.debit_on = datetime.now(UTC).date()
    await db.commit()
    await runner.drain_once()
    await db.refresh(charge)
    assert charge.status is ChargeStatus.notified, (
        "⚠️ a debit ran inside the 48-hour floor"
    )
    assert not payu_stub["si_transaction"]

    # 3. age the notice, and it goes through
    charge.predebit_sent_at = datetime.now(UTC) - timedelta(hours=49)
    await db.commit()
    await runner.drain_once()

    await db.refresh(charge)
    await db.refresh(row)
    assert charge.status is ChargeStatus.captured
    assert charge.gateway_payment_id is not None
    assert row.charges_collected == 2


async def test_the_notice_and_the_debit_quote_the_same_invoice_number(
    db, restaurant, sessions, payu_stub
):
    """⚠️ PayU REQUIRES IT, and it is why the value is a column rather than
    something each call site generates."""
    row = await _active(db, restaurant, instrument=MandateInstrument.card)
    runner = BillingReconciler(sessions)
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    await runner.drain_once()
    charge = [c for c in await _charges(db, row.id) if c.cycle_index == 2][0]
    charge.debit_on = datetime.now(UTC).date()
    charge.predebit_sent_at = datetime.now(UTC) - timedelta(hours=49)
    await db.commit()
    await runner.drain_once()

    assert payu_stub["pre_debit"][0]["invoice_display_number"]
    assert (
        payu_stub["pre_debit"][0]["invoice_display_number"]
        == payu_stub["si_transaction"][0]["invoice_display_number"]
    )


async def test_net_banking_skips_the_notice_entirely(
    db, restaurant, sessions, payu_stub
):
    """⚠️ Sending one anyway would delay every debit by two days, every month,
    for the length of the term."""
    row = await _active(db, restaurant, instrument=MandateInstrument.netbanking)
    runner = BillingReconciler(sessions)
    row.next_debit_on = datetime.now(UTC).date()
    await db.commit()

    await runner.drain_once()

    assert not payu_stub["pre_debit"], "net banking was sent a pre-debit notice"
    assert payu_stub["si_transaction"], "net banking was never debited"
    await db.refresh(row)
    assert row.charges_collected == 2


async def test_a_term_stops_at_its_last_cycle(db, restaurant, sessions, payu_stub):
    """⚠️ Nothing auto-renews. `next_debit_on` goes NULL and stays there."""
    row = await _active(db, restaurant, months=1)
    runner = BillingReconciler(sessions)

    # A one-month term collected its only cycle at consent.
    assert row.charges_collected == 1
    row.next_debit_on = datetime.now(UTC).date()
    await db.commit()

    await runner.drain_once()

    await db.refresh(row)
    assert row.charges_collected == 1, "a 1-month term collected a second charge"
    assert row.next_debit_on is None
    assert not payu_stub["si_transaction"]


async def test_two_ticks_do_not_open_two_charges(db, restaurant, sessions, payu_stub):
    """The constraint is the argument, but the runner should not lean on it."""
    row = await _active(db, restaurant)
    runner = BillingReconciler(sessions)
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    await runner.drain_once()
    await runner.drain_once()

    cycle2 = [c for c in await _charges(db, row.id) if c.cycle_index == 2]
    assert len(cycle2) == 1


async def test_an_unconfigured_deployment_does_nothing_quietly(
    db, restaurant, sessions, monkeypatch
):
    """A deployment with no PayU credentials has no subscriptions to collect."""
    monkeypatch.setattr(payu, "configured", lambda: False)
    counts = await BillingReconciler(sessions).drain_once()
    assert counts == {
        "chased": 0, "scheduled": 0, "notified": 0, "debited": 0, "settled": 0
    }
