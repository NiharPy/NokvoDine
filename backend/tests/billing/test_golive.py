"""The go-live gate: two facts, either order, and one direction only.

⚠️ THIS FILE IS WHERE §71.6 AND §124 ARE HELD APART. They look contradictory
until you notice they answer different questions, so the two halves are
asserted separately and neither is allowed to drift into the other:

    opening   needs terms AND a collected charge     (§124, new)
    staying   survives a failed charge               (§71.6, unchanged)

The last group is the one to read if you are about to add a "shut them off when
past_due" branch to `app/billing/golive.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.billing import golive, service
from app.models import Subscription, SubscriptionCharge, SubscriptionStatus
from app.models.subscription import ChargeStatus
from app.models.terms import CURRENT_VERSION, TermsAcceptance


async def _subscription(db, restaurant, **over):
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code=over.pop("plan_code", "growth_12"),
        term_months=over.pop("term_months", 12),
        status=over.pop("status", SubscriptionStatus.pending_mandate),
        mandate_txnid=over.pop("mandate_txnid", "nk1-2609-abcd"),
        **over,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _accept(db, restaurant, *, version=None):
    row = TermsAcceptance(
        restaurant_id=restaurant.id,
        version=version or CURRENT_VERSION,
        token_hash=f"hash-{restaurant.id}-{version or CURRENT_VERSION}",
        expires_at=datetime.now(UTC) + timedelta(days=1),
        accepted_at=datetime.now(UTC),
        accepted_name="Owner",
    )
    db.add(row)
    await db.commit()
    return row


# ---------------------------------------------------------------- the predicate


def test_neither_fact_opens_nothing():
    assert golive.ready_to_open(terms_accepted=False, subscription=None) is False


def test_terms_alone_does_not_open():
    """⚠️ THE CHANGE §124 MADE. Acceptance used to be the whole gate."""
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.pending_mandate,
        charges_collected=0,
    )
    assert golive.ready_to_open(terms_accepted=True, subscription=row) is False


def test_payment_alone_does_not_open():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.active,
        charges_collected=1,
    )
    assert golive.ready_to_open(terms_accepted=False, subscription=row) is False


def test_both_facts_open():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.active,
        charges_collected=1,
    )
    assert golive.ready_to_open(terms_accepted=True, subscription=row) is True


def test_paid_is_keyed_on_a_collected_charge_not_on_the_status():
    """⚠️ A status is a summary; a collected charge is a fact with a `mihpayid`
    behind it. An `active` subscription that has collected nothing has not
    paid, whatever its status column says."""
    claiming = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.active,
        charges_collected=0,
    )
    assert golive.paid(claiming) is False


def test_a_cancelled_subscription_that_once_paid_does_not_open_a_kitchen():
    """Twelve charges last year is not entitlement to trade today."""
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.cancelled,
        charges_collected=12,
    )
    assert golive.paid(row) is False
    assert golive.ready_to_open(terms_accepted=True, subscription=row) is False


def test_a_past_due_subscription_that_has_paid_can_still_open():
    """It paid once and then a charge failed. §71.6 says that is not a reason
    to keep it shut."""
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.past_due,
        charges_collected=3,
    )
    assert golive.ready_to_open(terms_accepted=True, subscription=row) is True


# ---------------------------------------------------------------- either order


async def test_payment_landing_second_opens_the_kitchen(db, restaurant):
    restaurant.accepts_orders = False
    row = await _subscription(db, restaurant)
    await _accept(db, restaurant)

    await service.apply_response(
        db,
        {
            "txnid": row.mandate_txnid,
            "status": "success",
            "mihpayid": "4039",
            "amount": "7500.00",
            "mode": "UPI",
        },
    )

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True


async def test_acceptance_landing_second_opens_the_kitchen(db, restaurant):
    restaurant.accepts_orders = False
    row = await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    await db.commit()

    opened = await golive.open_if_ready(db, restaurant, accepted=True)
    await db.commit()

    assert opened is True
    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True


async def test_the_first_fact_alone_opens_nothing(db, restaurant):
    restaurant.accepts_orders = False
    await _subscription(db, restaurant)
    await _accept(db, restaurant)
    await db.commit()

    opened = await golive.open_if_ready(db, restaurant)
    assert opened is False
    await db.refresh(restaurant)
    assert restaurant.accepts_orders is False


async def test_an_outdated_acceptance_does_not_count(db, restaurant):
    """A row for an older version is history, not consent to the text in force
    — the reading `app/api/terms.py` already took."""
    restaurant.accepts_orders = False
    await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    await _accept(db, restaurant, version="v0")
    await db.commit()

    assert await golive.terms_accepted(db, restaurant.id) is False
    assert await golive.open_if_ready(db, restaurant) is False


async def test_an_unaccepted_terms_row_does_not_count(db, restaurant):
    """A row exists from the moment the link is minted. `accepted_at` is the
    fact that matters."""
    restaurant.accepts_orders = False
    await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    db.add(
        TermsAcceptance(
            restaurant_id=restaurant.id,
            version=CURRENT_VERSION,
            token_hash="minted-not-accepted",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await db.commit()

    assert await golive.terms_accepted(db, restaurant.id) is False
    assert await golive.open_if_ready(db, restaurant) is False


async def test_opening_an_already_open_kitchen_is_a_no_op(db, restaurant):
    restaurant.accepts_orders = True
    await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )
    await _accept(db, restaurant)
    await db.commit()

    assert await golive.open_if_ready(db, restaurant) is False


# --------------------------------------------------- one direction only (§71.6)


async def test_a_failed_charge_leaves_an_open_kitchen_open(db, restaurant):
    """⚠️ THE ASSERTION THAT PROTECTS §71.6 FROM A FUTURE REFACTOR.

    Nothing in `app/billing/` may write `accepts_orders = False`. If somebody
    adds a "shut them off when past_due" branch, this fails.
    """
    restaurant.accepts_orders = True
    row = await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=2
    )
    charge = SubscriptionCharge(
        subscription_id=row.id,
        cycle_index=3,
        amount_paise=750_000,
        txnid="nk1-2611-fail",
        debit_on=datetime.now(UTC).date(),
        status=ChargeStatus.notified,
    )
    db.add(charge)
    await db.commit()
    await _accept(db, restaurant)

    await service.apply_response(
        db, {"txnid": "nk1-2611-fail", "status": "failure", "amount": "7500.00"}
    )

    await db.refresh(restaurant)
    await db.refresh(row)
    assert row.status is SubscriptionStatus.past_due
    assert restaurant.accepts_orders is True


async def test_open_if_ready_never_closes(db, restaurant):
    """Called on a cancelled subscription, against an open restaurant."""
    restaurant.accepts_orders = True
    await _subscription(db, restaurant, status=SubscriptionStatus.cancelled)
    await db.commit()

    await golive.open_if_ready(db, restaurant, accepted=False)

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True


# ------------------------------------------------------------------ why_not


def test_why_not_names_both_missing_facts():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.pending_mandate,
        charges_collected=0,
    )
    reason = golive.why_not(terms_accepted=False, subscription=row)
    assert "terms" in reason
    assert "payment" in reason


def test_why_not_names_only_the_payment_when_terms_are_in():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.pending_mandate,
        charges_collected=0,
    )
    reason = golive.why_not(terms_accepted=True, subscription=row)
    assert "terms" not in reason
    assert "payment" in reason


def test_why_not_is_none_when_ready():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.active,
        charges_collected=1,
    )
    assert golive.why_not(terms_accepted=True, subscription=row) is None


def test_why_not_says_so_when_there_is_no_subscription():
    assert "no subscription" in golive.why_not(terms_accepted=True, subscription=None)


def test_why_not_names_a_terminal_status_rather_than_the_payment():
    row = Subscription(
        plan_code="growth_12",
        term_months=12,
        status=SubscriptionStatus.cancelled,
        charges_collected=12,
    )
    assert "cancelled" in golive.why_not(terms_accepted=True, subscription=row)
