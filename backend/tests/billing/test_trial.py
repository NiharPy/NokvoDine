"""A month of a plan, paid for by nobody.

⚠️ **THIS FEATURE REVERSES §124 FOR A MONTH**, and these tests exist to hold
the reversal to exactly that. §124's rule is "nothing trades before the money has
moved once"; `golive.paid()` still means precisely that and is untouched, and
what a trial changes is `entitled()` — `paid() OR trialling()`. The first test
below asserts `paid()` did not quietly widen, because a change there would make
every "have they paid us" question in the system answer yes for a restaurant
that has paid nothing.

⚠️ AND EXPIRY IS THE FIRST THING IN BILLING THAT EVER CLOSES A KITCHEN, which
`golive.py` forbids in capitals in order to protect §71.6. The distinction is
that §71.6 shields a restaurant that HAS paid from a bank having a bad
afternoon; this closes one that never paid at the end of a window it was told
the length of. Tests below pin both halves: new orders stop, and orders already
in flight are not touched.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.billing import golive, trial
from app.models.plan import BY_CODE
from app.models.subscription import SERVING, Subscription, SubscriptionStatus

pytestmark = pytest.mark.asyncio


async def _subscription(db, restaurant, **kwargs):
    fields = {
        "restaurant_id": restaurant.id,
        "plan_code": "basic_1",
        "term_months": 1,
        "status": SubscriptionStatus.pending_mandate,
    }
    fields.update(kwargs)
    row = Subscription(**fields)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ------------------------------------------------------- what a trial grants


def test_paid_did_not_quietly_widen():
    """⚠️ THE GUARD ON §124. `paid()` must keep meaning "money has moved"; a
    trial is a second way through `entitled`, never a redefinition of the
    first."""
    trialling = Subscription(
        restaurant_id=1, plan_code="reminders_6", term_months=6,
        status=SubscriptionStatus.trialing, charges_collected=0,
        trial_ends_at=datetime.now(UTC) + timedelta(days=3),
    )

    assert golive.paid(trialling) is False
    assert golive.trialling(trialling) is True
    assert golive.entitled(trialling) is True


def test_a_trial_serves():
    assert SubscriptionStatus.trialing in SERVING


def test_a_trial_grants_the_one_month_plan_and_nothing_more():
    """⚠️ **EVERY FLAG FALSE, AND EACH IS ASSERTED SEPARATELY (§214).**

    `marketing` and `analytics` are what the 3-month plan and up are SOLD on,
    and a trial that carried them gave the sale away for free to somebody who
    may never pay. `priority` is the §64 one: paid placement decided on
    fairness rules written for money must not be bought by a restaurant that
    has paid none.

    Asserted as three facts rather than one `== basic_1`, because the failure
    this guards is somebody widening the trial to a plan that happens to carry
    one of them.
    """
    plan = BY_CODE[trial.TRIAL_PLAN_CODE]

    assert plan.marketing is False
    assert plan.analytics is False
    assert plan.priority is False
    assert plan.months == 1


async def test_starting_a_trial_opens_nothing_on_its_own(db, restaurant):
    """Terms are still required — `ready_to_open` takes both facts, and a trial
    only ever supplies one of them."""
    await _subscription(db, restaurant)
    subscription = await trial.start_trial(db, restaurant)
    await db.commit()

    assert golive.ready_to_open(terms_accepted=False, subscription=subscription) is False
    assert golive.ready_to_open(terms_accepted=True, subscription=subscription) is True


async def test_a_trial_carries_the_one_month_plan_code(db, restaurant):
    """⚠️ THE CODE IS WHAT GRANTS THE FEATURES. `require_plan` reads
    `BY_CODE[plan_code].marketing` and nothing else, and `features_for` reads
    the same column — so the code on the row IS the entitlement, and a trial
    writing `basic_1` is the whole of §214."""
    await _subscription(db, restaurant)

    subscription = await trial.start_trial(db, restaurant)

    assert subscription.plan_code == "basic_1"
    assert subscription.term_months == 1
    assert subscription.status is SubscriptionStatus.trialing
    assert subscription.charges_collected == 0


# ------------------------------------------------------------- once, ever


async def test_a_second_trial_is_refused(db, restaurant):
    """⚠️ THE WHOLE ENFORCEMENT IS `trial_started_at` BEING NEVER CLEARED."""
    await _subscription(db, restaurant)
    await trial.start_trial(db, restaurant)
    await db.commit()

    with pytest.raises(trial.TrialRefused, match="already used"):
        await trial.start_trial(db, restaurant)


async def test_an_expired_trial_still_counts_as_used(db, restaurant):
    """The marker survives expiry — otherwise a week's wait earns another week."""
    await _subscription(db, restaurant)
    subscription = await trial.start_trial(db, restaurant)
    subscription.trial_ends_at = datetime.now(UTC) - timedelta(days=1)
    await db.commit()
    await trial.expire_due(db)

    assert subscription.trial_started_at is not None
    with pytest.raises(trial.TrialRefused, match="already used"):
        await trial.start_trial(db, restaurant)


async def test_a_restaurant_that_has_paid_cannot_take_a_trial(db, restaurant):
    await _subscription(
        db, restaurant, status=SubscriptionStatus.active, charges_collected=1
    )

    with pytest.raises(trial.TrialRefused, match="already paid"):
        await trial.start_trial(db, restaurant)


async def test_a_cancelled_subscription_cannot_take_a_trial(db, restaurant):
    await _subscription(db, restaurant, status=SubscriptionStatus.cancelled)

    with pytest.raises(trial.TrialRefused, match="cancelled"):
        await trial.start_trial(db, restaurant)


async def test_no_subscription_is_a_refusal_not_a_crash(db, restaurant):
    with pytest.raises(trial.TrialRefused, match="no subscription"):
        await trial.start_trial(db, restaurant)


# ---------------------------------------------------------------- expiry


async def _expired(db, restaurant):
    await _subscription(db, restaurant)
    subscription = await trial.start_trial(db, restaurant)
    subscription.trial_ends_at = datetime.now(UTC) - timedelta(minutes=1)
    restaurant.accepts_orders = True
    await db.commit()
    return subscription


async def test_expiry_stops_new_orders(db, restaurant):
    """⚠️ THE FIRST THING IN BILLING THAT EVER CLOSES A KITCHEN. Narrow on
    purpose: a trial that never paid, at the end of a known window."""
    subscription = await _expired(db, restaurant)

    assert await trial.expire_due(db) == 1

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is False
    assert subscription.status is SubscriptionStatus.pending_mandate
    assert subscription.serving is False


async def test_an_unexpired_trial_is_left_alone(db, restaurant):
    await _subscription(db, restaurant)
    await trial.start_trial(db, restaurant)
    restaurant.accepts_orders = True
    await db.commit()

    assert await trial.expire_due(db) == 0

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True


async def test_expiry_does_not_touch_orders_in_flight(db, restaurant):
    """⚠️ CANCELLING LIVE ORDERS TO ENFORCE A BILLING STATE WOULD PUT A REAL
    MEAL ON THE FLOOR. The kitchen stops taking new ones; the food somebody is
    waiting for arrives."""
    from app.models.order import Order, OrderItem, OrderStatus

    cooking = Order(
        restaurant_id=restaurant.id, code="NT000001", diner_wa_id="919000000099",
        status=OrderStatus.preparing, subtotal_paise=40000, tax_paise=2000,
        delivery_paise=3900, service_paise=750, total_paise=46650, is_demo=False,
        paid_at=datetime.now(UTC), accepted_at=datetime.now(UTC),
    )
    cooking.items = [OrderItem(name="Biryani", price_paise=40000, qty=1)]
    db.add(cooking)
    await db.commit()

    await _expired(db, restaurant)

    await trial.expire_due(db)

    await db.refresh(cooking)
    assert cooking.status is OrderStatus.preparing
    assert cooking.cancelled_by is None


async def test_expiring_twice_closes_nothing_twice(db, restaurant):
    await _expired(db, restaurant)

    assert await trial.expire_due(db) == 1
    assert await trial.expire_due(db) == 0


async def test_paying_after_expiry_reopens_through_the_ordinary_gate(
    db, restaurant
):
    """⚠️ NO BESPOKE CONVERSION PATH. `pending_mandate` is where a newly
    onboarded restaurant already sits, so the trial rejoins the normal road."""
    subscription = await _expired(db, restaurant)
    await trial.expire_due(db)
    await db.refresh(restaurant)
    assert restaurant.accepts_orders is False

    # The owner completes checkout and the first charge lands.
    subscription.status = SubscriptionStatus.active
    subscription.charges_collected = 1
    await db.commit()

    assert await golive.open_if_ready(
        db, restaurant, accepted=True, subscription=subscription
    ) is True
    assert restaurant.accepts_orders is True


async def test_every_trial_ends_on_the_same_date(db, restaurant):
    """⚠️ THE DEADLINE ITSELF, AND THAT IT IS NOT A DURATION (§243).

    `test_the_countdown_never_reads_zero_while_open` only ever asserted that
    `days_left` agreed with the configured window, which held for any value and
    said nothing about the commercial term. The term has now changed shape
    twice — 7 days, then 30, now a shared date — and before this test nothing
    in the suite would have noticed any of it.

    Two restaurants, started at different moments, must land on ONE instant.
    That is the whole difference between a launch offer and a per-restaurant
    window, and it is the property a reader reaching for `started + something`
    would break.
    """
    from app.models.restaurant import Restaurant

    await _subscription(db, restaurant)
    first = await trial.start_trial(db, restaurant)
    await db.commit()

    later = Restaurant(slug="rest_test_002", name="Second Kitchen", tax_rate=0.05)
    db.add(later)
    await db.commit()
    await db.refresh(later)
    await _subscription(db, later)
    second = await trial.start_trial(db, later)

    assert trial.TRIAL_ENDS_AT == datetime(2027, 1, 1, tzinfo=UTC)
    assert trial._aware(first.trial_ends_at) == trial.TRIAL_ENDS_AT
    assert trial._aware(second.trial_ends_at) == trial.TRIAL_ENDS_AT
    # Started apart, ending together — so the window lengths actually differ.
    assert first.trial_started_at != second.trial_started_at


async def test_midnight_utc_so_a_new_years_eve_dinner_finishes(db, restaurant):
    """⚠️ THE 5h30m THAT DECIDES WHETHER KITCHENS CLOSE MID-SERVICE.

    Midnight IST on 1 January is `2026-12-31T18:30Z` — peak dinner on the
    busiest night of the year, when every trialling kitchen would stop taking
    orders mid-rush. Midnight UTC is 05:30 IST on 1 January, after that night
    has finished. The instant is a commercial decision, not a formatting
    detail, so it is asserted rather than left to whoever edits the constant.
    """
    assert trial.TRIAL_ENDS_AT.tzinfo is UTC
    assert trial.TRIAL_ENDS_AT > datetime(2026, 12, 31, 18, 30, tzinfo=UTC)


async def test_the_offer_closes_itself_and_says_so(db, restaurant, monkeypatch):
    """⚠️ IT WILL START REFUSING WITH NO DEPLOY AND NOBODY CHANGING ANYTHING.

    Once the date passes, every caller is refused for a reason that has nothing
    to do with the restaurant in front of the rep. Checked FIRST, and worded so
    it cannot be mistaken for a fault in the row — a rep told "this restaurant
    has already used its free trial" about a brand-new restaurant goes looking
    for a bug that is not there.
    """
    await _subscription(db, restaurant)
    monkeypatch.setattr(
        trial, "_now", lambda: datetime(2027, 1, 1, 0, 0, 1, tzinfo=UTC)
    )

    with pytest.raises(trial.TrialRefused) as refused:
        await trial.start_trial(db, restaurant)

    message = str(refused.value)
    assert "1 January 2027" in message
    assert "Nothing is wrong with this restaurant" in message
    # And it is the OFFER that closed, not any of the record-specific refusals.
    assert "already used" not in message


async def test_a_trial_started_before_the_deadline_is_untouched_by_it(
    db, restaurant, monkeypatch
):
    """⚠️ THE DATE PASSING DOES NOT RETROACTIVELY SHORTEN A LIVE TRIAL.

    `trial_ends_at` is copied at `start_trial` and never re-read, so a
    restaurant that got in before the deadline keeps exactly the window it was
    given. `expire_due` is what closes it, on its own clock.
    """
    await _subscription(db, restaurant)
    subscription = await trial.start_trial(db, restaurant)
    assert trial._aware(subscription.trial_ends_at) == trial.TRIAL_ENDS_AT

    monkeypatch.setattr(
        trial, "_now", lambda: datetime(2026, 12, 25, tzinfo=UTC)
    )
    # A week to go on Christmas Day, and still trialling.
    assert subscription.trialling is True
    assert trial.days_left(subscription) == 7


async def test_the_countdown_never_reads_zero_while_open(db, restaurant):
    """A countdown that hits zero with the kitchen still open is a screen
    nobody believes the next time it says something."""
    await _subscription(db, restaurant)
    subscription = await trial.start_trial(db, restaurant)

    subscription.trial_ends_at = datetime.now(UTC) + timedelta(minutes=5)
    assert trial.days_left(subscription) == 1

    subscription.trial_ends_at = datetime.now(UTC) - timedelta(minutes=5)
    assert trial.days_left(subscription) is None


# ------------------------------------- converting a trial that agreed nothing
#
# ⚠️ **THIS IS THE OTHER HALF OF §215, AND WITHOUT IT A TRIAL IS A DEAD END.**
# A trial is sold with no plan and no price, so its row carries the trial plan
# and a `monthly_paise` of 0 — a figure outside the range a rep may agree,
# which is exactly what makes it unmistakable for a deal. Something has to be
# able to turn that into a sale, and `POST .../subscription/checkout` is it.


async def test_a_trials_placeholder_price_cannot_become_a_mandate(db, restaurant):
    """⚠️ THE REFUSAL THAT MAKES 0 SAFE TO STORE.

    `consent_form` freezes `monthly_paise` onto a mandate as `plan_amount`,
    `plan_max_amount` and `authorization_amount`, which the bank honours for
    the whole term. A placeholder reaching that call would debit a real account
    forever on a price nobody said out loud — so the check sits in the module
    where the number stops being editable, not only in the browser.
    """
    from app.billing.service import price_is_agreed

    row = await _subscription(db, restaurant, monthly_paise=0)
    await trial.start_trial(db, restaurant)
    await db.commit()

    assert price_is_agreed(row) is False


async def test_an_agreed_price_is_what_makes_a_row_convertible(db, restaurant):
    """The same predicate, the other way — so the card and the gateway path
    cannot disagree about whether a restaurant has a deal."""
    from app.billing.service import price_is_agreed
    from app.models.plan import MIN_MONTHLY_PAISE, MONTHLY_PAISE

    agreed = await _subscription(db, restaurant, monthly_paise=MIN_MONTHLY_PAISE)
    assert price_is_agreed(agreed) is True

    agreed.monthly_paise = MONTHLY_PAISE
    assert price_is_agreed(agreed) is True

    # ⚠️ AND A FIGURE ABOVE THE CEILING IS NOT "AGREED" EITHER. Nobody may sign
    # a restaurant up for more than the sheet allows, so a row carrying one is
    # as unusable as a placeholder — and failing closed is the safe direction
    # for a number a mandate is about to freeze.
    agreed.monthly_paise = MONTHLY_PAISE + 1
    assert price_is_agreed(agreed) is False
