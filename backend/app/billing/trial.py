"""A plan paid for by nobody, until a date in the calendar.

⚠️ **THE TRIAL IS A DEADLINE, NOT A DURATION, AND THAT IS THE WHOLE SHAPE OF
THIS MODULE SINCE §243.** Every trial ends at `TRIAL_ENDS_AT` — the same
instant for everybody — so what a restaurant gets depends on when it onboards:
seventy days in October, four days after Christmas, and nothing at all once the
date passes. It was a fixed 7 days until 2026-10-19 and a fixed 30 until
2026-10-20.

⚠️ **SO `start_trial` CAN REFUSE FOR A REASON THAT HAS NOTHING TO DO WITH THE
RESTAURANT.** The fourth refusal below is "the offer has closed", and it will
begin firing for every caller on its own, with no deploy and nobody having
changed anything. That is intended; what must not happen is it reading as a
fault in the restaurant's record. See the message.

⚠️ **THIS REVERSES §124's RULE UNTIL THAT DATE, AND THAT IS THE POINT RATHER
THAN A SIDE EFFECT.** The rule is "nothing trades before the money has moved once", and
`golive.paid()` still enforces it word for word — untouched. What changed is
that `ready_to_open` asks `entitled()`, which is `paid() OR trialling()`. A
reader who instead widens `paid()` has erased the distinction: everything that
asks "has this restaurant actually paid us" would start answering yes.

⚠️ **AND EXPIRY IS THE FIRST THING IN `app/billing/` THAT EVER CLOSES A
KITCHEN.** `golive.py` says in capitals that nothing here writes
`accepts_orders = False`, and that rule exists to protect §71.6: a charge that
fails does NOT switch a paying restaurant off, because a bank outage is not a
decision to stop paying and the diners would notice first.

A trial ending is not that case, and the difference is the whole justification:

    §71.6   a restaurant that HAS paid, whose gateway had a bad afternoon
    here    a restaurant that has never paid, at the end of a window it was
            told the length of before it started

⚠️ SO THE EXCEPTION IS NARROW AND MUST STAY NARROW. If this is ever widened to
`past_due`, or to "cancelled", it becomes exactly the branch §71.6 forbids.

⚠️ **AND WHAT A TRIAL GRANTS IS NARROW TOO, SINCE §214: THE 1-MONTH PLAN.** A
trial opens the kitchen and nothing else — no marketing, no analytics, no
promoted placement. "Serving" and "entitled to the features of the plan the rep
sold" are two different facts, and `TRIAL_PLAN_CODE` is the second one.

WHAT EXPIRY ACTUALLY DOES

    status   trialing -> pending_mandate    (already outside `SERVING`)
    kitchen  accepts_orders = False          (new orders stop)
    in flight  untouched                     (cooking and delivery finish)

`pending_mandate` is where a newly onboarded restaurant already sits, so
converting afterwards needs no bespoke path: the owner completes checkout, the
first charge lands, and `open_if_ready` reopens the kitchen through the ordinary
gate. The trial is a detour that rejoins the normal road.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import BY_CODE
from app.models.restaurant import Restaurant
from app.models.subscription import Subscription, SubscriptionStatus

log = logging.getLogger("nokvo.billing.trial")

#: When every trial ends, whenever it started. A launch offer with a deadline,
#: not a per-restaurant window.
#:
#: ⚠️ **MIDNIGHT UTC, WHICH IS 05:30 IST ON 1 JANUARY — AND THE ALTERNATIVE
#: WOULD CLOSE KITCHENS DURING NEW YEAR'S EVE DINNER.** Midnight IST on 1
#: January is `2026-12-31T18:30Z`, which is peak dinner service on the busiest
#: night of the year: every trialling kitchen would stop taking orders mid-rush.
#: This instant is both the literal reading of "1 January 2027" in the only
#: timezone this codebase stores (`app/core/db.py` is UTC throughout, and
#: nothing in `app/billing/` has ever handled IST) and the one that lets that
#: night finish. It hands diners 5h30m more than an IST reading, never less.
#:
#: ⚠️ **CHANGING THIS DOES NOT MOVE A TRIAL THAT HAS ALREADY STARTED.**
#: `trial_ends_at` is copied from here at `start_trial` and never recomputed —
#: `models/subscription.py` has the reason. So moving the date forward does not
#: extend anybody already on a trial, and moving it back does not cut them off.
#: Both would need a deliberate backfill, which is its own change.
#:
#: ⚠️ **AND WHEN THIS DATE PASSES THE FEATURE TURNS ITSELF OFF.** No deploy, no
#: flag: `start_trial` simply refuses everybody. Extending the offer is an edit
#: here; ending it deliberately is deleting the trial, and letting it lapse by
#: accident looks identical to both from the outside. Whoever is here in
#: December should decide which one they mean.
TRIAL_ENDS_AT = datetime(2027, 1, 1, tzinfo=UTC)

#: What a trial unlocks. **The 1-month plan** — `Nokvo Dine access`, which in
#: machine terms is every feature flag FALSE: no marketing, no analytics, no
#: priority.
#:
#: ⚠️ **IT WAS `reminders_6` AND NARROWING IT IS THE POINT, NOT A TYPO.** A
#: trial is a way in, not a sample of the expensive plans: free days that
#: carried twice-weekly marketing and the analytics pages gave away the exact
#: things the 3-, 6-, 9- and 12-month plans are sold ON, to somebody who may
#: never pay. What a trial is for is proving the kitchen can take orders over
#: WhatsApp, and that is `basic_1` in full.
#:
#: ⚠️ **`priority` STAYING FALSE REMAINS LOAD-BEARING, AND IS NOW FALSE BY
#: CONSTRUCTION.** §64 constrains paid placement in discovery, and a free trial
#: that bought promoted ranking would put an unpaid restaurant above paying ones
#: on fairness rules written for money. Under `reminders_6` that held because
#: the 6-month plan happens not to carry it; under `basic_1` nothing carries.
#: Do not "simplify" this to a richer plan on the grounds that priority is the
#: only dangerous flag — marketing and analytics are the two being sold.
TRIAL_PLAN_CODE = "basic_1"


class TrialRefused(Exception):
    """This restaurant may not start a trial, and the message says why."""


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    """SQLite reads `DateTime(timezone=True)` back naive; Postgres does not."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def days_left(subscription: Subscription | None) -> int | None:
    """Whole days remaining, rounded UP. None when not trialling.

    ⚠️ ROUNDED UP, SO THE LAST DAY READS "1 day left" RATHER THAN "0". A
    countdown that reaches zero while the kitchen is still open is a screen
    nobody believes the next time it says something.
    """
    if subscription is None or not subscription.trialling:
        return None
    remaining = _aware(subscription.trial_ends_at) - _now()
    return max(1, math.ceil(remaining.total_seconds() / 86_400))


async def start_trial(db: AsyncSession, restaurant: Restaurant) -> Subscription:
    """Put this restaurant on a free trial. Once, ever.

    ⚠️ **FOUR REFUSALS, AND EACH IS A DIFFERENT KIND OF "NO".** They are
    separate messages rather than one because the remedies differ completely:
    one is "the offer has closed", one is "you have had yours", one is "you
    already have a plan", and one is "there is nothing to attach this to".

    ⚠️ **THE FIRST ONE IS NOT ABOUT THIS RESTAURANT AT ALL**, and it is checked
    first for that reason: after `TRIAL_ENDS_AT` the answer is the same for
    every caller and none of the record-specific refusals below is the truth. A
    rep who read "this restaurant has already used its free trial" about a
    brand-new restaurant would go looking for a bug in the row.

    ⚠️ IT DOES NOT REQUIRE THE TERMS TO BE ACCEPTED FIRST, and that is not an
    omission. `open_if_ready` is written so acceptance and entitlement can land
    in either order, minutes or days apart — whichever is second opens the
    kitchen. Demanding an order here would break a property that already works.
    """
    # ⚠️ **FLUSHED FIRST, BECAUSE THE SESSION DOES NOT AUTOFLUSH.**
    # `app/core/db.py` builds `SessionLocal` with `autoflush=False`, so a
    # `Subscription` the caller added in this same transaction is pending and a
    # `SELECT` cannot see it. Onboarding adds exactly that row a few lines
    # before calling here (`app/api/admin.py:create_restaurant`), which made
    # EVERY trial onboarding fail on the refusal below — a message whose whole
    # purpose is to describe a state a fresh restaurant cannot be in.
    #
    # It belongs here rather than at the call site: this function's refusals are
    # only truthful if its SELECT can see the caller's work, and a second caller
    # would otherwise walk into the same trap. Flushing cannot commit anything —
    # the transaction is still the caller's to commit or roll back.
    # ⚠️ BEFORE THE FLUSH AND BEFORE ANY QUERY. It needs nothing from the
    # database, and asking the database first would make an expired offer look
    # like whatever the row happens to say.
    if _now() >= TRIAL_ENDS_AT:
        raise TrialRefused(
            f"The free trial offer closed on "
            f"{TRIAL_ENDS_AT:%-d %B %Y}. Nothing is wrong with this "
            f"restaurant — the trial ran until that date for everybody who "
            f"onboarded before it, and a plan has to be agreed instead."
        )
    await db.flush()
    subscription = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant.id)
    )
    if subscription is None:
        raise TrialRefused(
            "This restaurant has no subscription to attach a trial to."
        )
    if subscription.trial_started_at is not None:
        raise TrialRefused(
            "This restaurant has already used its free trial. It can be done "
            "once."
        )
    if subscription.charges_collected >= 1:
        # Belt and braces beside the status check below: a subscription that has
        # collected money is not a candidate however its status reads.
        raise TrialRefused(
            "This restaurant has already paid for a plan, so a trial would take "
            "something away rather than give it."
        )
    if subscription.status is not SubscriptionStatus.pending_mandate:
        raise TrialRefused(
            f"A trial can only start from a new subscription, and this one is "
            f"{subscription.status.value}."
        )

    plan = BY_CODE[TRIAL_PLAN_CODE]
    started = _now()

    # ⚠️ THE PLAN CODE IS WHAT GRANTS THE FEATURES. `campaigns.require_plan`
    # reads `BY_CODE[plan_code].marketing` and nothing else, so a trial that
    # left the code alone would unlock nothing at all.
    #
    # ⚠️ AND `term_months` HERE IS NOT A COMMITMENT. This module's sibling says
    # those columns are "what was committed to"; a trial commits to nothing.
    #
    # ⚠️ **THIS OVERWRITE IS NOT UNDONE ANYWHERE, AND THE COMMENT THAT SAID IT
    # WAS HAS BEEN REMOVED BECAUSE IT WAS FALSE.** It read "both are rewritten
    # when the owner picks a real plan at checkout" — `plan_code` is written in
    # exactly two places in the application, `api/admin.py:create_restaurant`
    # and this line, and checkout only ever READS it to build the mandate
    # (`billing/service.py`). So a rep who sells `growth_12` and ticks the trial
    # leaves a row that says `basic_1` forever, and `RestaurantCreateIn.
    # free_trial` is promising "the only record of what was agreed in the room"
    # that this line destroys. Narrowing the trial made the loss bigger, not
    # new. See README §214 — it is a separate decision, deliberately not
    # smuggled in here.
    subscription.plan_code = plan.code
    subscription.term_months = plan.months
    subscription.status = SubscriptionStatus.trialing
    subscription.trial_started_at = started
    # ⚠️ THE SHARED DEADLINE, NOT `started + something`. Two restaurants
    # onboarded two months apart end on the same day, which is what makes this
    # a launch offer rather than a per-restaurant window.
    subscription.trial_ends_at = TRIAL_ENDS_AT

    log.warning(
        "restaurant %s started its free trial: %s features until %s",
        restaurant.id, plan.code, subscription.trial_ends_at,
    )
    return subscription


async def expire_due(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Close every trial whose window has passed. Returns how many.

    ⚠️ **THE ONE PLACE IN BILLING THAT WRITES `accepts_orders = False`** — see
    the module docstring for why this case and no other.

    ⚠️ AND IT TOUCHES NOTHING IN FLIGHT. Orders already cooking or out for
    delivery are not cancelled, refunded or moved: the kitchen stops taking NEW
    ones, and the food somebody is waiting for arrives. Cancelling live orders
    to enforce a billing state would put a real meal on the floor over a
    subscription question.
    """
    when = now or _now()
    rows = (
        await db.execute(
            select(Subscription).where(
                Subscription.status == SubscriptionStatus.trialing,
                Subscription.trial_ends_at.is_not(None),
            )
        )
    ).scalars().all()

    closed = 0
    for subscription in rows:
        if _aware(subscription.trial_ends_at) > when:
            continue

        subscription.status = SubscriptionStatus.pending_mandate
        restaurant = await db.get(Restaurant, subscription.restaurant_id)
        if restaurant is not None and restaurant.accepts_orders:
            restaurant.accepts_orders = False
            log.warning(
                "restaurant %s closed: its free trial ended at %s and nothing "
                "has been paid",
                restaurant.id, subscription.trial_ends_at,
            )
        closed += 1

    if closed:
        await db.commit()
    return closed
