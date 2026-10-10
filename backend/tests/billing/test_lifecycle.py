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
from sqlalchemy import delete, select

from app.billing import cashfree, schedule, service
from app.billing.reconciler import BillingReconciler
from app.models import (
    ChargeStatus,
    MandateInstrument,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)


@pytest.fixture
def open_hours(monkeypatch):
    """Outside NPCI's quiet windows, whatever time the suite actually runs.

    ⚠️ WITHOUT THIS THE CHAIN TEST IS A CLOCK TEST. UPI debits are deferred
    between 10:00–13:00 and 17:00–21:30 IST, so a suite run at 17:11 sees the
    runner correctly decline to debit and reads it as a broken chain. It caught
    exactly that once. The deferral itself is asserted below, deliberately,
    rather than left to whoever runs the tests at the wrong hour.
    """
    monkeypatch.setattr(schedule, "in_quiet_window", lambda now=None: False)


@pytest.fixture
def gateway(monkeypatch):
    """Cashfree, answering happily and recording what it was asked.

    ⚠️ **ONE OUTBOUND CALL WHERE PayU NEEDED TWO.** The stub used to carry
    `pre_debit` AND `si_transaction`, in that order, 48 hours apart. Cashfree
    takes a single `charge` with the date on it and sends the pre-debit notice
    itself — §131. The shape of this fixture is the clearest statement of what
    the migration actually removed.
    """
    calls = {"charge": [], "payments": [], "subscription": []}

    async def charge(**kw):
        calls["charge"].append(kw)
        return {"cf_payment_id": f"cf-{len(calls['charge'])}", "payment_status": "PENDING"}

    async def get_subscription_payments(subscription_id):
        calls["payments"].append(subscription_id)
        return {"data": []}

    async def get_subscription(subscription_id):
        calls["subscription"].append(subscription_id)
        return {"subscription_status": "INITIALIZED"}

    monkeypatch.setattr(cashfree, "configured", lambda: True)
    monkeypatch.setattr(cashfree, "charge", charge)
    monkeypatch.setattr(
        cashfree, "get_subscription_payments", get_subscription_payments
    )
    monkeypatch.setattr(cashfree, "get_subscription", get_subscription)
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
            "status": "SUCCESS",
            "payment_id": "mandate-4039",
            "amount": "7500.00",
            "instrument": {
                "upi": "UPI", "card": "CARD", "netbanking": "NET_BANKING"
            }[instrument.value],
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
    db, restaurant, sessions, gateway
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


async def test_a_cycle_walks_schedule_submit_captured(
    db, restaurant, sessions, gateway, open_hours
):
    """⚠️ THE CHAIN, AND IT IS ONE STEP SHORTER THAN IT WAS.

    PayU needed schedule → notify → wait 48 hours → debit. Cashfree needs
    schedule → submit, with the date on the call, and the money moves on that
    date. `_settle_pending` is what learns the outcome, which makes the stage
    that used to be a safety net the ordinary path.
    """
    row = await _active(db, restaurant)
    runner = BillingReconciler(sessions)

    # Bring cycle 2 into range: due in three days.
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    counts = await runner.drain_once()
    assert counts["scheduled"] == 1, counts
    assert counts["submitted"] == 1, counts

    charges = await _charges(db, row.id)
    cycle2 = [c for c in charges if c.cycle_index == 2]
    assert len(cycle2) == 1
    charge = cycle2[0]
    assert charge.status is ChargeStatus.submitted
    assert charge.gateway_payment_id is not None
    assert gateway["charge"], "the charge was never handed over"

    # ⚠️ THE DATE TRAVELS WITH THE CALL. Under PayU the debit date lived in our
    # scheduler and the call said "now"; here it is Cashfree's to execute.
    assert gateway["charge"][0]["schedule_date"].startswith(
        charge.debit_on.isoformat()
    )
    assert gateway["charge"][0]["payment_id"] == charge.txnid
    assert gateway["charge"][0]["subscription_id"] == row.mandate_txnid


async def test_a_charge_is_never_submitted_inside_the_notice_floor(
    db, restaurant, sessions, gateway
):
    """⚠️ THE 48-HOUR FLOOR BECAME A 25-HOUR ONE, AND IT IS STILL A FLOOR.

    Cashfree sends the notice, but it still has to land before the date we name.
    A cycle that comes due with too little notice has its DATE moved rather than
    the rule bent — the same decision the PayU runner made, for the same reason:
    an under-notified debit is refused by the bank and counts against the
    mandate.
    """
    row = await _active(db, restaurant)
    runner = BillingReconciler(sessions)
    row.next_debit_on = datetime.now(UTC).date()
    await db.commit()

    await runner.drain_once()

    charge = [c for c in await _charges(db, row.id) if c.cycle_index == 2][0]
    assert not gateway["charge"], "a charge was submitted inside the notice floor"
    assert charge.debit_on > datetime.now(UTC).date(), "the date should have moved"
    assert charge.status is ChargeStatus.scheduled


async def test_a_upi_charge_is_scheduled_outside_npci_quiet_hours(
    db, restaurant, sessions, gateway
):
    """⚠️ **WHERE THE QUIET WINDOWS SURVIVED THE GATEWAY CHANGE.**

    Under PayU the runner executed the debit, so honouring NPCI's off-peak
    request meant deferring our own call. Cashfree executes on a date we hand
    over — so the courtesy now lives in the INSTANT we name, and handing over a
    bare date would have quietly stopped honouring it.
    """
    row = await _active(db, restaurant, instrument=MandateInstrument.upi)
    runner = BillingReconciler(sessions)
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    await runner.drain_once()

    when = datetime.fromisoformat(
        gateway["charge"][0]["schedule_date"].replace("Z", "+00:00")
    )
    assert not schedule.in_quiet_window(when)


async def test_every_instrument_takes_the_same_path_now(
    db, restaurant, sessions, gateway
):
    """⚠️ NET BANKING USED TO SKIP THE NOTICE, AND THAT DISTINCTION IS GONE.

    PayU documented the pre-debit notification as required for cards and UPI but
    not net banking, so `needs_predebit` existed and the runner branched on it —
    a net-banking mandate that waited 48 hours for a notice nothing expected
    would have debited two days late every month. Cashfree owns the notice, so
    there is no branch left to get wrong.
    """
    for instrument in (
        MandateInstrument.upi,
        MandateInstrument.card,
        MandateInstrument.netbanking,
    ):
        gateway["charge"].clear()
        restaurant_row = await _active(db, restaurant, instrument=instrument)
        restaurant_row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
        await db.commit()

        await BillingReconciler(sessions).drain_once()

        assert gateway["charge"], f"{instrument.value} was never submitted"
        await db.execute(delete(SubscriptionCharge))
        await db.execute(delete(Subscription))
        await db.commit()


async def test_a_term_stops_at_its_last_cycle(db, restaurant, sessions, gateway):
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
    assert not gateway["charge"]


async def test_two_ticks_do_not_open_two_charges(db, restaurant, sessions, gateway):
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
    """A deployment with no Cashfree credentials has nothing to COLLECT.

    ⚠️ "NOTHING TO COLLECT" IS NOT "NOTHING TO DO". Trial expiry runs above the
    credentials gate on purpose — a trial is a clock, not a charge — so the tick
    still sweeps. See the test directly below, which is the half that matters.
    """
    monkeypatch.setattr(cashfree, "configured", lambda: False)
    counts = await BillingReconciler(sessions).drain_once()
    assert counts == {
        "chased": 0,
        "scheduled": 0,
        "submitted": 0,
        "settled": 0,
        "trials_expired": 0,
    }


async def test_a_trial_still_expires_without_cashfree_credentials(
    db, restaurant, sessions, monkeypatch
):
    """⚠️ THE ONE FAILURE MODE WHERE AN UNPAID RESTAURANT TRADES FOREVER.

    If expiry sat below the `configured()` early return, a deployment with no
    gateway would keep every trial open indefinitely — and the restaurants most
    likely to be on one are exactly those a deployment is still being set up
    around.
    """
    from datetime import UTC, datetime, timedelta

    from app.billing import trial
    from app.models.subscription import Subscription, SubscriptionStatus

    monkeypatch.setattr(cashfree, "configured", lambda: False)
    db.add(
        Subscription(
            restaurant_id=restaurant.id,
            plan_code=trial.TRIAL_PLAN_CODE,
            term_months=1,
            status=SubscriptionStatus.trialing,
            trial_started_at=datetime.now(UTC) - timedelta(days=8),
            trial_ends_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    restaurant.accepts_orders = True
    await db.commit()

    counts = await BillingReconciler(sessions).drain_once()

    assert counts["trials_expired"] == 1
    await db.refresh(restaurant)
    assert restaurant.accepts_orders is False


# ------------------------------------------------------- NPCI's quiet windows
#
# ⚠️ **THESE MOVED, THEY DID NOT GO.** Under PayU the runner executed the debit,
# so honouring NPCI's off-peak request meant DEFERRING our own call — and the
# tests drove the runner during a window and asserted it held off. Cashfree
# executes on a date we hand over, so the courtesy now lives in the INSTANT
# `schedule.schedule_at` names, and the assertion moved with it. Deleting these
# outright would have been the easy reading and the wrong one: the rule is
# NPCI's, not PayU's.


async def test_a_upi_charge_never_lands_inside_a_quiet_window(
    db, restaurant, sessions, gateway
):
    """⚠️ DEFERRED, NEVER FAILED — still true, at a different layer.

    Fabricating a failure would put a `failed` row and a `past_due` subscription
    behind a rule that refused nothing. Now the charge simply carries an hour
    outside the window, so there is nothing to fail.
    """
    row = await _active(db, restaurant, instrument=MandateInstrument.upi)
    runner = BillingReconciler(sessions)
    row.next_debit_on = (datetime.now(UTC) + timedelta(days=3)).date()
    await db.commit()

    await runner.drain_once()

    when = datetime.fromisoformat(
        gateway["charge"][0]["schedule_date"].replace("Z", "+00:00")
    )
    assert not schedule.in_quiet_window(when)
    await db.refresh(row)
    assert row.status is SubscriptionStatus.active, "a deferral marked it past_due"


def test_a_card_charge_is_not_moved_for_a_upi_rule():
    """⚠️ UPI AUTOPAY ONLY. The guidance concerns the UPI rails; moving a card
    debit for it would delay money for a rule never addressed to cards."""
    on = date(2026, 10, 1)

    assert schedule.schedule_at(on, "card") == schedule.schedule_at(on, "upi")
    assert schedule.quiet_hours_apply("upi") is True
    assert schedule.quiet_hours_apply("card") is False


def test_the_quiet_windows_cannot_starve_a_debit():
    """⚠️ A GUARD ON THE CONSTANTS THEMSELVES. Widening them until they covered
    a whole day would mean a debit is never scheduled, and the symptom would be
    an unpaid subscription rather than an error."""
    assert schedule.quiet_windows_leave_room()
