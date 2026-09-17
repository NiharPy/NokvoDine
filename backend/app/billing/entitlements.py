"""What one restaurant's plan grants, in one place.

⚠️ **THE CONSOLE MUST NOT DERIVE THIS FROM ITS OWN PLAN TABLE.** `lib/api.ts`
carries a copy of `PLANS` for the pricing cards — labels, perks, months — and
that copy has ALREADY DRIFTED: its `Plan` type has `priority` and no
`marketing`, so it cannot answer the question the nav needs to ask and would
answer a related one wrongly if somebody added the field by hand. The server
owns what a plan grants; the browser is told.

⚠️ **AND WHAT THE NAV SHOWS IS AN AFFORDANCE, NEVER A BOUNDARY.** Hiding a tab
tidies a toolbar; it refuses nothing. Every gated surface keeps its own
server-side check — `campaigns.require_plan` and `analytics.require_analytics` —
and both would still refuse a request from a restaurant whose nav had been
edited in a browser. A tab is not a permission.

⚠️ AN ABSENT SUBSCRIPTION GRANTS NOTHING, which is `require_plan`'s existing
rule: `basic_1` is the cheapest real plan, so a restaurant with no row at all has
bought less than that, and failing open would make every gate decorative for
exactly the accounts most likely to be mid-onboarding.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import BY_CODE
from app.models.subscription import Subscription


@dataclass(frozen=True)
class Features:
    """The booleans, and nothing derived from a label.

    Mirrors the flags on `app/models/plan.py:Plan` one for one. It is
    deliberately not the `Plan` itself: a plan carries a price, a term and
    marketing copy, none of which the console needs to decide what to render,
    and shipping them would invite a UI that quotes a price from a session
    payload.
    """

    marketing: bool = False
    analytics: bool = False
    priority: bool = False


NOTHING = Features()


async def features_for(db: AsyncSession, restaurant_id: int | None) -> Features:
    """What this restaurant's plan unlocks right now.

    ⚠️ READS `plan_code` AND NOT `status`, which is exactly what
    `campaigns.require_plan` does. Matching it is the point: two gates that
    disagree about whether a `past_due` restaurant may send a campaign is a
    worse bug than either answer, and changing that rule is a separate decision
    from this one.
    """
    if restaurant_id is None:
        return NOTHING

    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    plan = BY_CODE.get(row.plan_code) if row else None
    if plan is None:
        return NOTHING

    return Features(
        marketing=plan.marketing,
        analytics=plan.analytics,
        priority=plan.priority,
    )
