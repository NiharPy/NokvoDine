"""Leaving: the balance, the term, the shutdown and the purge. README §182.

⚠️ **EVERY ASSERTION HERE GUARDS EITHER SOMEBODY'S MONEY OR SOMEBODY'S DATA**,
which is why there are this many for one button. The four that matter most:

    pressing does not end anything          — the money has to land first
    `status` does not move at press time    — they paid for this term
    the kitchen shuts only on the OWNER'S   — `golive.py` forbids anything else
      date                                    closing a kitchen from billing
    invoices survive the purge              — GST, and a published promise
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.billing import cancellation
from app.core.db import as_utc
from app.models.subscription import Subscription, SubscriptionStatus

pytestmark = pytest.mark.asyncio


async def _subscription(db, restaurant, **kwargs):
    fields = {
        "restaurant_id": restaurant.id,
        "plan_code": "reminders_6",
        "term_months": 6,
        "status": SubscriptionStatus.active,
        "monthly_paise": 250_000,
        "charges_collected": 1,
        # ⚠️ 155 DAYS IS FIVE WHOLE 30-DAY MONTHS WITH ROOM TO SPARE.
        # `months_remaining` floors, so 150 days is FOUR — the part-day
        # goes, then the part-month. A fixture on the boundary would make
        # every balance assertion below depend on the clock.
        "term_ends_at": datetime.now(UTC) + timedelta(days=155),
    }
    fields.update(kwargs)
    row = Subscription(**fields)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ------------------------------------------------------------- what is owed


async def test_the_balance_uses_the_negotiated_price_not_the_catalogue(
    db, restaurant
):
    """⚠️ THE MISTAKE WITH A TRACK RECORD. `plan.monthly_paise` is a ₹7,500
    CEILING; `api/billing.py` displayed it instead of the row for long enough
    to reach an owner's screen. Reading it here would overcharge every
    restaurant that ever negotiated, at the moment they are already leaving."""
    row = await _subscription(db, restaurant, monthly_paise=250_000)

    assert cancellation.months_remaining(row) == 5
    assert cancellation.balance_paise(row) == 5 * 250_000
    assert cancellation.balance_paise(row) != 5 * 750_000


async def test_the_part_month_in_progress_is_not_charged_again(db, restaurant):
    """⚠️ IT ROUNDS DOWN, AND THAT IS THE DIRECTION IT MUST ROUND. The month
    being served has already been debited; counting it would bill twice."""
    row = await _subscription(
        db, restaurant, term_ends_at=datetime.now(UTC) + timedelta(days=59)
    )

    assert cancellation.months_remaining(row) == 1


async def test_a_final_month_owes_nothing(db, restaurant):
    row = await _subscription(
        db, restaurant, term_ends_at=datetime.now(UTC) + timedelta(days=5)
    )

    assert cancellation.balance_paise(row) == 0


# --------------------------------------------------------- pressing the button


async def test_starting_a_cancellation_ends_nothing(db, restaurant):
    """⚠️ THE WHOLE POINT OF SPLITTING `start` FROM `complete`. An owner who
    opens the dialog and closes the tab has cancelled nothing, and the
    remainder of their term is still owed."""
    row = await _subscription(db, restaurant)

    txnid, balance = await cancellation.start(db, row)

    assert txnid.startswith("xk"), "the prefix routes the webhook"
    assert balance > 0
    assert row.cancel_requested_at is None, "nothing is recorded yet"
    assert row.cancel_effective_on is None
    assert row.status is SubscriptionStatus.active


async def test_a_second_cancellation_is_refused(db, restaurant):
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)

    with pytest.raises(cancellation.CancellationError):
        await cancellation.start(db, row)


# --------------------------------------------------- completing, and the term


async def test_completing_does_not_touch_status_or_priority(db, restaurant):
    """⚠️ **THE DESIGN DECISION THIS FEATURE TURNS ON.**
    `Subscription.has_priority` requires `status is active`. Flipping to
    `cancelled` when the owner presses the button would strip discovery
    priority from a restaurant that has paid for this term and is still being
    served under it."""
    row = await _subscription(db, restaurant, plan_code="growth_12")
    assert row.has_priority is True

    await cancellation.complete(db, row)

    assert row.status is SubscriptionStatus.active, "they bought the term"
    assert row.has_priority is True, "and they keep what it bought"
    assert row.cancel_requested_at is not None
    assert row.serving is True


async def test_service_ends_at_this_terms_end_however_late_they_press(
    db, restaurant
):
    """⚠️ TERMS §12.1 WANTS 30 DAYS' NOTICE OR THE TERM RENEWS. README §182
    waives that for a self-serve press: a button that quietly commits somebody
    to another six months for pressing it 29 days early is a dark pattern, not
    a notice period."""
    ends = datetime.now(UTC) + timedelta(days=3)
    row = await _subscription(db, restaurant, term_ends_at=ends)

    await cancellation.complete(db, row)

    assert row.cancel_effective_on is not None
    assert abs((row.cancel_effective_on - ends).total_seconds()) < 2


# ----------------------------------------------------------- the money landing


async def test_an_unpaid_balance_records_no_cancellation(db, restaurant):
    """Terms §12.2 makes the remainder payable on leaving. A cancellation
    recorded before that lands is a restaurant that left without settling."""
    row = await _subscription(db, restaurant)
    txnid, _ = await cancellation.start(db, row)
    await db.commit()

    await cancellation.apply_payment(db, txnid, {"status": "failed"})

    await db.refresh(row)
    assert row.cancel_requested_at is None


async def test_a_paid_balance_records_the_cancellation(db, restaurant):
    row = await _subscription(db, restaurant)
    txnid, _ = await cancellation.start(db, row)
    await db.commit()

    await cancellation.apply_payment(db, txnid, {"status": "success"})

    await db.refresh(row)
    assert row.cancel_requested_at is not None
    assert row.cancel_effective_on is not None


async def test_a_redelivered_verdict_does_not_end_it_twice(db, restaurant):
    """Cashfree retries. A second run would call a gateway that has already
    cancelled the mandate."""
    row = await _subscription(db, restaurant)
    txnid, _ = await cancellation.start(db, row)
    await db.commit()
    await cancellation.apply_payment(db, txnid, {"status": "success"})
    await db.refresh(row)
    first = row.cancel_requested_at

    await cancellation.apply_payment(db, txnid, {"status": "success"})

    await db.refresh(row)
    assert row.cancel_requested_at == first


async def test_an_unknown_txnid_is_ignored_rather_than_raising(db, restaurant):
    """A test key pointed at a live endpoint produces ids we have never seen,
    and Cashfree retries anything it is told failed."""
    await cancellation.apply_payment(db, "xk999-0000-deadbeef", {"status": "success"})


# ------------------------------------------------------------- changing minds


async def test_reactivating_clears_the_cancellation(db, restaurant):
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    await db.commit()

    await cancellation.reactivate(db, row)

    assert cancellation.pending(row) is False
    assert row.cancel_effective_on is None
    assert row.ended_at is None


async def test_reactivating_never_hands_out_a_second_free_trial(db, restaurant):
    """⚠️ `trial_started_at` IS THE ONCE-EVER MARKER AND IS NEVER CLEARED —
    "not on expiry, not on conversion, not on cancellation". Resetting it here
    would make leaving and returning a way to earn another free week."""
    started = datetime.now(UTC) - timedelta(days=90)
    row = await _subscription(db, restaurant, trial_started_at=started)
    await cancellation.complete(db, row)

    await cancellation.reactivate(db, row)

    # `as_utc`, because SQLite hands back a naive datetime and Postgres an
    # aware one — the same reason `app/chat/idle.py` insists on it.
    assert as_utc(row.trial_started_at) == started


async def test_reactivating_after_the_term_ended_needs_a_new_mandate(
    db, restaurant
):
    """Cashfree has no un-cancel. `pending_mandate` is the one state
    `service.consent_form` will register a new standing instruction from."""
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.ended_at = datetime.now(UTC)
    row.status = SubscriptionStatus.cancelled
    await db.commit()

    await cancellation.reactivate(db, row)

    assert row.status is SubscriptionStatus.pending_mandate


# -------------------------------------------------- the term ending, and after


async def _sweeper(sessions):
    from app.billing.cancellation import CancellationSweeper

    return CancellationSweeper(sessions)


async def test_the_kitchen_stays_open_until_the_owners_date(
    db, restaurant, sessions
):
    """⚠️ `golive.py` FORBIDS `app/billing/` CLOSING A KITCHEN AT ALL, and this
    module is the second exception ever. The condition must stay a date the
    OWNER set — a sweeper that shut a kitchen one day early would be taking
    away service that was paid for."""
    restaurant.accepts_orders = True
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    await db.commit()

    ended = await (await _sweeper(sessions)).drain_once()

    await db.refresh(restaurant)
    await db.refresh(row)
    assert ended["ended"] == 0
    assert restaurant.accepts_orders is True, "the term has not run out"
    assert row.status is SubscriptionStatus.active


async def test_the_term_running_out_shuts_the_kitchen(db, restaurant, sessions):
    restaurant.accepts_orders = True
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.cancel_effective_on = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()

    ended = await (await _sweeper(sessions)).drain_once()

    await db.refresh(restaurant)
    await db.refresh(row)
    assert ended["ended"] == 1
    assert restaurant.accepts_orders is False
    assert row.status is SubscriptionStatus.cancelled
    assert row.ended_at is not None


async def test_ending_a_term_is_idempotent(db, restaurant, sessions):
    """`ended_at` is what stops the second pass, so a restart mid-sweep does
    not shut a kitchen twice or re-release a number already handed back."""
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.cancel_effective_on = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()
    sweeper = await _sweeper(sessions)
    await sweeper.drain_once()

    again = await sweeper.drain_once()

    assert again["ended"] == 0


async def test_a_restaurant_that_never_cancelled_is_never_touched(
    db, restaurant, sessions
):
    """⚠️ THE GUARD ON THE §71.6 EXCEPTION. The query must select on the
    owner's own date and nothing else — not `past_due`, not a gateway verdict,
    not a term that merely expired."""
    restaurant.accepts_orders = True
    await _subscription(
        db, restaurant, term_ends_at=datetime.now(UTC) - timedelta(days=400)
    )
    await db.commit()

    ended = await (await _sweeper(sessions)).drain_once()

    await db.refresh(restaurant)
    assert ended["ended"] == 0
    assert restaurant.accepts_orders is True


# ---------------------------------------------------------------- the purge


async def test_the_purge_does_nothing_until_it_is_switched_on(
    db, restaurant, sessions, monkeypatch
):
    """⚠️ THE ONLY UNATTENDED HARD DELETE IN THE SYSTEM, AND IT DEFAULTS OFF.
    Every other loop sends a message or moves a status."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "cancellation_purge_enabled", False)
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.ended_at = datetime.now(UTC) - timedelta(days=90)
    await db.commit()

    result = await (await _sweeper(sessions)).drain_once()

    assert result["purged"] == 0


async def test_the_purge_waits_the_full_thirty_days(
    db, restaurant, sessions, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "cancellation_purge_enabled", True)
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.ended_at = datetime.now(UTC) - timedelta(days=29)
    await db.commit()

    result = await (await _sweeper(sessions)).drain_once()

    assert result["purged"] == 0


async def test_the_purge_destroys_the_restaurant_but_keeps_the_invoice(
    db, restaurant, sessions, monkeypatch
):
    """⚠️ **THE ASSERTION THE WHOLE RETENTION CHANGE EXISTS FOR.** GST requires
    a tax invoice for up to 8 years and
    `app/legal/restaurant-deletion/v1.md` §4.1 promises restaurants exactly
    that in writing. `invoices` cascaded until README §182 — so a purge on a
    timer would have broken a published undertaking, unattended, every time it
    ran."""
    from app.core.config import settings
    from app.models.invoice import Invoice

    monkeypatch.setattr(settings, "cancellation_purge_enabled", True)
    row = await _subscription(db, restaurant)
    invoice = Invoice(
        restaurant_id=restaurant.id,
        order_id=None,
        number=1,
        financial_year="2026-27",
        supplied_at=datetime.now(UTC),
        supplier_legal_name="Nihar's Biriyani",
        supplier_trade_name="Nihar's Biriyani",
        supplier_address="Road No 12, Banjara Hills, Hyderabad 500034",
        supplier_gstin="36AAAAA0000A1Z5",
        supplier_state_code="36",
        recipient_name="A Diner",
        recipient_address="Flat 402, Sai Residency, Hyderabad",
        taxable_paise=47_620,
        cgst_paise=1_190,
        sgst_paise=1_190,
        total_paise=50_000,
        tax_rate_percent=5,
    )
    db.add(invoice)
    await cancellation.complete(db, row)
    row.ended_at = datetime.now(UTC) - timedelta(days=31)
    await db.commit()
    restaurant_id = restaurant.id

    result = await (await _sweeper(sessions)).drain_once()

    assert result["purged"] == 1
    async with sessions() as fresh:
        from sqlalchemy import select

        from app.models.restaurant import Restaurant

        gone = await fresh.scalar(
            select(Restaurant).where(Restaurant.id == restaurant_id)
        )
        assert gone is None, "the restaurant is destroyed"

        kept = (await fresh.execute(select(Invoice))).scalars().all()
        assert len(kept) == 1, "the tax invoice survives"
        assert kept[0].restaurant_id is None, "orphaned, not deleted"
        # ⚠️ AND IT IS STILL A VALID DOCUMENT. The supplier identity is copied
        # onto the row at issue, which is the only reason SET NULL is safe here.
        assert kept[0].supplier_gstin == "36AAAAA0000A1Z5"


async def test_the_purge_leaves_an_audit_row_naming_what_it_destroyed(
    db, restaurant, sessions, monkeypatch
):
    """⚠️ `admin_audit_log` CARRIES NO FK TO `restaurants`, so it survives the
    cascade and becomes the only remaining evidence the tenant existed."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "cancellation_purge_enabled", True)
    row = await _subscription(db, restaurant)
    await cancellation.complete(db, row)
    row.ended_at = datetime.now(UTC) - timedelta(days=31)
    slug = restaurant.slug
    await db.commit()

    await (await _sweeper(sessions)).drain_once()

    async with sessions() as fresh:
        from sqlalchemy import select

        from app.models.audit import AdminAuditEvent

        events = (await fresh.execute(select(AdminAuditEvent))).scalars().all()
        purge = [e for e in events if e.action == "restaurant.purged"]
        assert len(purge) == 1
        assert purge[0].detail["slug"] == slug
        # No actor: that is the point of the feature, and inventing one would
        # put a person's name on a delete nobody performed.
        assert purge[0].actor_user_id is None
        assert purge[0].actor_name == "cancellation-sweeper"
