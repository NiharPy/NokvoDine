"""Seven days of a plan, paid for by nobody.

⚠️ **THIS REVERSES §124's RULE FOR A WEEK, AND THAT IS THE POINT RATHER THAN A
SIDE EFFECT.** The rule is "nothing trades before the money has moved once", and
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

WHAT EXPIRY ACTUALLY DOES

    status   trialing -> pending_mandate    (already outside `SERVING`)
    kitchen  accepts_orders = False          (new orders stop)
    in flight  untouched                     (cooking and delivery finish)

`pending_mandate` is where a newly onboarded restaurant already sits, so
converting afterwards needs no bespoke path: the owner completes checkout, the
first charge lands, and `open_if_ready` reopens the kitchen through the ordinary
gate. The trial is a seven-day detour that rejoins the normal road.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import BY_CODE
from app.models.restaurant import Restaurant
from app.models.subscription import Subscription, SubscriptionStatus

log = logging.getLogger("nokvo.billing.trial")

#: How long a trial runs. ⚠️ CHANGING THIS DOES NOT MOVE AN EXISTING TRIAL —
#: `trial_ends_at` is frozen at start precisely so a restaurant mid-trial cannot
#: gain or lose days because somebody edited a number.
TRIAL_DAYS = 7

#: What a trial unlocks. The 6-month plan, which in machine terms means
#: `marketing=True` and `priority=False`.
#:
#: ⚠️ **`priority` STAYING FALSE IS LOAD-BEARING.** §64 constrains paid
#: placement in discovery, and a free trial that bought promoted ranking would
#: put an unpaid restaurant above paying ones on fairness rules written for
#: money. The 9- and 12-month plans are the only ones that carry it, and a trial
#: deliberately is not one of them.
TRIAL_PLAN_CODE = "reminders_6"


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

    ⚠️ **THREE REFUSALS, AND EACH IS A DIFFERENT KIND OF "NO".** They are
    separate messages rather than one because the remedies differ completely:
    one is "you have had yours", one is "you already have a plan", and one is
    "there is nothing to attach this to".

    ⚠️ IT DOES NOT REQUIRE THE TERMS TO BE ACCEPTED FIRST, and that is not an
    omission. `open_if_ready` is written so acceptance and entitlement can land
    in either order, minutes or days apart — whichever is second opens the
    kitchen. Demanding an order here would break a property that already works.
    """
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
    # Both are rewritten when the owner picks a real plan at checkout, which is
    # the moment a commitment actually happens.
    subscription.plan_code = plan.code
    subscription.term_months = plan.months
    subscription.status = SubscriptionStatus.trialing
    subscription.trial_started_at = started
    subscription.trial_ends_at = started + timedelta(days=TRIAL_DAYS)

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
