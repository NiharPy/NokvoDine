"""What a verified PayU response does to a subscription — and what it must not.

⚠️ THE PROPERTY THIS FILE HAS ALWAYS PROTECTED IS THAT A KITCHEN KEEPS WORKING.
A charge fails for reasons that have nothing to do with willingness to pay — a
bank outage, a daily limit, a mandate that lapsed when a card was reissued. A
restaurant discovering mid-dinner that its bot has stopped answering diners is a
far worse outcome than a week of unpaid service, and it is the DINERS who notice
first. §71.6, and §124 did not touch it.

⚠️ WHAT §124 DID CHANGE IS THE OTHER DIRECTION, and this file now asserts both
halves: a restaurant does not OPEN until a charge lands, and once open it is not
SHUT by one that does not. Those are different questions asked at different
moments, and the tests are grouped to keep them apart.

The second theme here is idempotence. PayU delivers the same verdict by browser
redirect and by webhook, sometimes a day apart, and the reconciler may ask again
on top. Every "twice" test below is a real sequence, not a hypothetical.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.billing import service
from app.models import (
    ChargeStatus,
    MandateInstrument,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)

pytestmark = pytest.mark.asyncio

MANDATE_TXNID = "nk1-2609-abcd"


async def _subscription(db, restaurant, **over):
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code=over.pop("plan_code", "growth_12"),
        term_months=over.pop("term_months", 12),
        status=over.pop("status", SubscriptionStatus.pending_mandate),
        mandate_txnid=over.pop("mandate_txnid", MANDATE_TXNID),
        **over,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _charge(db, subscription, **over):
    row = SubscriptionCharge(
        subscription_id=subscription.id,
        cycle_index=over.pop("cycle_index", 2),
        attempt_no=over.pop("attempt_no", 1),
        amount_paise=over.pop("amount_paise", 750_000),
        txnid=over.pop("txnid", "nk1-2610-beef"),
        debit_on=over.pop("debit_on", datetime.now(UTC).date()),
        status=over.pop("status", ChargeStatus.notified),
        **over,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _response(**over) -> dict:
    """A verified PayU form. The hash is absent on purpose — `apply_response`
    is only ever called after `payu.verify_response` has accepted one, and a
    test that re-signed here would be testing the signer twice."""
    fields = {
        "txnid": MANDATE_TXNID,
        "status": "SUCCESS",
        "payment_id": "403993715524582001",
        "amount": "7500.00",
        "instrument": "UPI",
    }
    fields.update(over)
    return fields


# ------------------------------------------------------- the consent transaction


async def test_a_successful_consent_registers_the_mandate_and_collects_cycle_one(
    db, restaurant
):
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response())

    await db.refresh(row)
    assert row.status is SubscriptionStatus.active
    assert row.mandate_id == "403993715524582001"
    assert row.mandate_instrument is MandateInstrument.upi
    assert row.mandate_registered_at is not None
    assert row.charges_collected == 1
    assert row.last_charge_paise == 750_000
    assert row.term_started_at is not None
    assert row.term_ends_at is not None


async def test_the_consent_transaction_gets_a_ledger_row(db, restaurant):
    """⚠️ The money moved, so there must be a row with the `mihpayid` on it.

    Otherwise `charges_collected` is a number with nothing behind it, and
    `uq_charge_live` would let the reconciler schedule cycle 1 all over again.
    """
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response())

    charge = await db.scalar(
        select(SubscriptionCharge).where(
            SubscriptionCharge.subscription_id == row.id,
            SubscriptionCharge.cycle_index == 1,
        )
    )
    assert charge is not None
    assert charge.status is ChargeStatus.captured
    assert charge.gateway_payment_id == "403993715524582001"
    assert charge.amount_paise == 750_000


async def test_the_next_debit_is_one_month_out_not_today(db, restaurant):
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response())

    await db.refresh(row)
    today = datetime.now(UTC).date()
    assert row.next_debit_on is not None
    assert row.next_debit_on > today
    assert (row.next_debit_on - today).days >= 27


async def test_a_pending_consent_leaves_the_subscription_unmandated(db, restaurant):
    """A UPI mandate awaiting approval on the owner's phone. The reconciler
    chases it; nothing is claimed in the meantime."""
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response(status="pending"))

    await db.refresh(row)
    assert row.status is SubscriptionStatus.pending_mandate
    assert row.charges_collected == 0
    assert row.mandate_id is None


async def test_a_failed_consent_is_not_halted(db, restaurant):
    """⚠️ The owner can try again with another card. `halted` is for a mandate
    PayU itself gave up on, and using it here would end a relationship over one
    declined card."""
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response(status="FAILED"))

    await db.refresh(row)
    assert row.status is SubscriptionStatus.pending_mandate
    assert row.charges_collected == 0


async def test_a_redelivered_consent_does_not_collect_twice(db, restaurant):
    """⚠️ THE REAL SEQUENCE: the browser redirect arrives, then the webhook
    carrying the same verdict. Both are genuine and both are verified."""
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response())
    await service.apply_response(db, _response())

    await db.refresh(row)
    assert row.charges_collected == 1
    charges = (
        await db.scalars(
            select(SubscriptionCharge).where(
                SubscriptionCharge.subscription_id == row.id
            )
        )
    ).all()
    assert len(charges) == 1


async def test_a_late_consent_does_not_revive_a_cancelled_subscription(db, restaurant):
    row = await _subscription(db, restaurant, status=SubscriptionStatus.cancelled)

    await service.apply_response(db, _response())

    await db.refresh(row)
    assert row.status is SubscriptionStatus.cancelled
    assert row.charges_collected == 0


async def test_a_late_consent_does_not_revive_a_halted_subscription(db, restaurant):
    row = await _subscription(db, restaurant, status=SubscriptionStatus.halted)

    await service.apply_response(db, _response())

    await db.refresh(row)
    assert row.status is SubscriptionStatus.halted


@pytest.mark.parametrize(
    ("instrument", "expected"),
    [
        ("UPI", MandateInstrument.upi),
        ("CARD", MandateInstrument.card),
        ("NET_BANKING", MandateInstrument.netbanking),
        # ⚠️ PayU'S TWO-LETTER CODES STILL MAP, and that is deliberate — see
        # `service._INSTRUMENTS`. Any row written before §131 holds one of these.
        ("CC", MandateInstrument.card),
        ("DC", MandateInstrument.card),
        ("NB", MandateInstrument.netbanking),
    ],
)
async def test_the_instrument_is_recorded_because_the_debit_depends_on_it(
    db, restaurant, instrument, expected
):
    """⚠️ STILL LOAD-BEARING, FOR ONE REASON RATHER THAN THREE. Cards needed an
    `invoiceDisplayNumber` and UPI a `mandateSeqNo` under PayU, and net banking
    skipped the notice entirely — all three gone. What survives is NPCI's
    off-peak request, which applies to UPI alone and shapes the instant
    `schedule.schedule_at` hands over."""
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response(instrument=instrument))

    await db.refresh(row)
    assert row.mandate_instrument is expected


# ------------------------------------------------------------ recurring debits


async def test_a_captured_debit_counts_and_schedules_the_next(db, restaurant):
    row = await _subscription(
        db,
        restaurant,
        status=SubscriptionStatus.active,
        charges_collected=1,
        term_started_at=datetime.now(UTC) - timedelta(days=30),
    )
    charge = await _charge(db, row)

    await service.apply_response(
        db, _response(txnid=charge.txnid, status="SUCCESS", payment_id="999")
    )

    await db.refresh(row)
    await db.refresh(charge)
    assert charge.status is ChargeStatus.captured
    assert charge.gateway_payment_id == "999"
    assert row.charges_collected == 2
    assert row.next_debit_on is not None


async def test_a_failed_debit_marks_past_due_and_keeps_serving(db, restaurant):
    """⚠️ §71.6, THE HALF THAT SURVIVED. Still serving."""
    row = await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    charge = await _charge(db, row)

    await service.apply_response(
        db, _response(txnid=charge.txnid, status="FAILED", reason="insufficient")
    )

    await db.refresh(row)
    await db.refresh(charge)
    assert row.status is SubscriptionStatus.past_due
    assert row.serving is True
    assert row.past_due_since is not None
    assert charge.status is ChargeStatus.failed
    assert "insufficient" in charge.last_error


async def test_a_failed_debit_never_shuts_the_kitchen(db, restaurant):
    """⚠️ THE ASSERTION §71.6 DESERVED AND NEVER HAD.

    Nothing in `app/billing/` may write `accepts_orders = False`. This is that
    rule as a test rather than as a comment.
    """
    restaurant.accepts_orders = True
    row = await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    charge = await _charge(db, row)

    await service.apply_response(db, _response(txnid=charge.txnid, status="FAILED"))

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True


async def test_a_success_clears_the_behind_marker(db, restaurant):
    """So `past_due_since` means "currently behind", not "was ever behind"."""
    row = await _subscription(
        db,
        restaurant,
        status=SubscriptionStatus.past_due,
        charges_collected=1,
        past_due_since=datetime.now(UTC) - timedelta(days=3),
        term_started_at=datetime.now(UTC) - timedelta(days=30),
    )
    charge = await _charge(db, row)

    await service.apply_response(
        db, _response(txnid=charge.txnid, status="SUCCESS", payment_id="999")
    )

    await db.refresh(row)
    assert row.past_due_since is None
    assert row.status is SubscriptionStatus.active


async def test_a_redelivered_debit_does_not_count_twice(db, restaurant):
    row = await _subscription(
        db,
        restaurant,
        status=SubscriptionStatus.active,
        charges_collected=1,
        term_started_at=datetime.now(UTC) - timedelta(days=30),
    )
    charge = await _charge(db, row)
    payload = _response(txnid=charge.txnid, status="SUCCESS", payment_id="999")

    await service.apply_response(db, payload)
    await service.apply_response(db, payload)

    await db.refresh(row)
    assert row.charges_collected == 2


async def test_a_pending_debit_then_captured_counts_once(db, restaurant):
    """The UPI sequence: submitted, pending for ten minutes, then captured."""
    row = await _subscription(
        db,
        restaurant,
        status=SubscriptionStatus.active,
        charges_collected=1,
        term_started_at=datetime.now(UTC) - timedelta(days=30),
    )
    charge = await _charge(db, row)

    await service.apply_response(db, _response(txnid=charge.txnid, status="pending"))
    await db.refresh(charge)
    assert charge.status is ChargeStatus.pending
    await db.refresh(row)
    assert row.charges_collected == 1

    await service.apply_response(
        db, _response(txnid=charge.txnid, status="SUCCESS", payment_id="999")
    )
    await db.refresh(row)
    assert row.charges_collected == 2


async def test_the_last_cycle_of_a_term_schedules_no_further_debit(db, restaurant):
    """⚠️ Inventing a debit date here would auto-renew a commitment that ended,
    and what happens at term end is undecided (§124)."""
    row = await _subscription(
        db,
        restaurant,
        plan_code="basic_1",
        term_months=1,
        status=SubscriptionStatus.active,
        charges_collected=0,
        term_started_at=datetime.now(UTC) - timedelta(days=30),
    )
    charge = await _charge(db, row, cycle_index=1, txnid="nk1-2610-last")

    await service.apply_response(
        db, _response(txnid=charge.txnid, status="SUCCESS", payment_id="999")
    )

    await db.refresh(row)
    assert row.charges_collected == 1
    assert row.next_debit_on is None


# ----------------------------------------------------------------- the unknown


async def test_an_unknown_txnid_is_ignored_not_failed(db, restaurant):
    """⚠️ Normal when a test key and a live key point at one endpoint. An error
    here would make PayU retry somebody else's transaction forever."""
    assert await service.apply_response(db, _response(txnid="not-ours")) is None


async def test_a_response_with_no_txnid_is_ignored(db, restaurant):
    assert await service.apply_response(db, _response(txnid="")) is None


# ---------------------------------------------------------------- the amount


async def test_an_odd_paise_amount_survives_the_round_trip(db, restaurant):
    """⚠️ THE FLOAT TRAP. `int(float("0.29") * 100)` is 28.

    Not a realistic subscription price, but this is the one place money arrives
    as text, and the parser must be right for every string PayU can send.
    """
    assert service._amount_paise({"amount": "0.29"}) == 29
    assert service._amount_paise({"amount": "0.57"}) == 57
    assert service._amount_paise({"amount": "7500.00"}) == 750_000


async def test_an_unreadable_amount_falls_back_to_the_plan_price(db, restaurant):
    row = await _subscription(db, restaurant)

    await service.apply_response(db, _response(amount="not-a-number"))

    await db.refresh(row)
    assert row.last_charge_paise == 750_000


# ------------------------------------------------------------------ priority


async def test_priority_needs_an_active_mandate(db, restaurant):
    """"Choose the 12-month plan, never pay" must not buy ranking."""
    row = await _subscription(db, restaurant, plan_code="growth_12")
    assert row.has_priority is False

    await service.apply_response(db, _response())
    await db.refresh(row)
    assert row.has_priority is True


async def test_a_plan_without_priority_never_has_it(db, restaurant):
    row = await _subscription(db, restaurant, plan_code="basic_1", term_months=1)
    await service.apply_response(db, _response())
    await db.refresh(row)
    assert row.status is SubscriptionStatus.active
    assert row.has_priority is False


# -------------------------------------------------------- what serves, and not


async def test_pending_mandate_no_longer_serves(db, restaurant):
    """⚠️ THE HARD GATE, AS ONE ASSERTION. This reverses §71.6's first half;
    `app/models/subscription.py` records why."""
    row = await _subscription(db, restaurant, status=SubscriptionStatus.pending_mandate)
    assert row.serving is False


@pytest.mark.parametrize(
    ("status", "serving"),
    [
        (SubscriptionStatus.pending_mandate, False),
        (SubscriptionStatus.active, True),
        (SubscriptionStatus.past_due, True),
        (SubscriptionStatus.cancelled, False),
        (SubscriptionStatus.halted, False),
    ],
)
async def test_what_serves(db, restaurant, status, serving):
    row = await _subscription(db, restaurant, status=status)
    assert row.serving is serving


# ------------------------------------- a real PayU reply, captured 2026-09-13
#
# ⚠️ NOT INVENTED. This is `verify_payment`'s actual answer for a real consent
# transaction driven through `test.payu.in` — a UPI mandate that reached the
# bank and was declined. It is pinned here because probing the sandbox found two
# bugs that no hand-written fixture would have: PayU names the amount `amt` on
# this surface and `amount` on the checkout response, and it reports an unknown
# transaction as a VALUE (`status: "Not Found"`) rather than by omitting it.

#: ⚠️ A REAL PayU REPLY, CAPTURED FROM PRODUCTION ON 2026-09-13, AND KEPT
#: AFTER THE GATEWAY CHANGED. It is evidence rather than a fixture: it is what
#: proved `verify_payment` sends `amt` and not `amount`, and that
#: `net_amount_debit` is `0.00` on a failure and must never be read as the
#: charge. Both bugs are about `_amount_paise`, which §131 did not touch — so
#: deleting this would delete the only proof those readings are right, to tidy
#: away a shape no longer on the wire.
REAL_FAILED_CONSENT = {
    "mihpayid": "613345778913123664",
    "amt": "7500.00",
    "transaction_amount": "7500.00",
    "txnid": "nk99-2609-49871ac9",
    "additional_charges": "0.00",
    "productinfo": "NOKVO Dine 12 Months",
    "firstname": "Deccan Dum House",
    "udf1": "", "udf2": "", "udf3": "", "udf4": "Created", "udf5": "",
    "field9": "|Transaction Failed at bank end.",
    "addedon": "2026-09-13 02:02:18",
    "payment_source": "sist",
    "error_Message": "Bank was unable to authenticate.",
    "net_amount_debit": "0.00",
    "mode": "UPI",
    "PG_TYPE": "UPI-PG",
    "bankcode": "UPI",
    "status": "failure",
    "unmappedstatus": "failed",
}


def test_the_real_reply_reads_as_a_failure():
    assert service.verdict(REAL_FAILED_CONSENT["status"]) == "failure"


def test_the_real_reply_names_its_instrument():
    """⚠️ IT SAYS `mode`, NOT `instrument`, BECAUSE IT IS A PayU REPLY.

    The normalisation §131 introduced happens at the edges — `_verdict_from` and
    `_as_verdict` — so this raw capture is read here with the key it actually
    carries. That `_INSTRUMENTS` still recognises `UPI` is the point.
    """
    assert (
        service.instrument_of({"instrument": REAL_FAILED_CONSENT["mode"]})
        is MandateInstrument.upi
    )


def test_the_amount_is_read_from_amt_not_only_from_amount():
    """⚠️ THE BUG. `verify_payment` sends no `amount` field at all.

    A reader that knew only `amount` returned None here, and the caller fell
    back to the figure we EXPECTED — recording our own hope rather than what
    PayU moved.
    """
    assert "amount" not in REAL_FAILED_CONSENT
    assert service._amount_paise(REAL_FAILED_CONSENT) == 750_000


def test_the_checkout_shape_still_wins_when_both_are_present():
    """`amount` is the webhook's own field and is preferred where it exists."""
    both = {**REAL_FAILED_CONSENT, "amount": "1.00"}
    assert service._amount_paise(both) == 100


def test_net_amount_debit_is_never_trusted_for_the_charge():
    """⚠️ It reads "0.00" on a FAILURE. Trusting it first would record a
    successful-looking ₹0 charge the moment it disagreed with `amt`."""
    assert REAL_FAILED_CONSENT["net_amount_debit"] == "0.00"
    assert service._amount_paise(REAL_FAILED_CONSENT) == 750_000


async def test_a_real_failed_consent_leaves_the_restaurant_shut(db, restaurant):
    """End to end, on PayU's own words: nothing opens and nothing is collected."""
    restaurant.accepts_orders = False
    row = await _subscription(db, restaurant, mandate_txnid="nk99-2609-49871ac9")

    await service.apply_response(db, REAL_FAILED_CONSENT)

    await db.refresh(row)
    await db.refresh(restaurant)
    assert row.status is SubscriptionStatus.pending_mandate
    assert row.charges_collected == 0
    assert row.mandate_id is None
    assert restaurant.accepts_orders is False
