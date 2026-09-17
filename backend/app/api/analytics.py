"""Analytics summary.

Aggregation runs in the database, not in Python over a full table scan — this
has to stay honest once a restaurant has thousands of orders.

Cancelled orders are excluded from revenue and from everything else; every
other state is money the restaurant expects.

⚠️ That last sentence used to read "only `new` and `completed`", and the code
matched it. `preparing` and `out_for_delivery` were added on 2026-08-18 (README
§27) and this was never updated, so for three days every order actually in the
kitchen was missing from revenue, from the order count, and from the top-items
list. The set now comes from `COUNTED` in `app/models/order.py`, which derives
itself from the enum — a literal tuple cannot notice a new state.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models import COUNTED, Order, OrderItem, OrderStatus
from app.schemas.order import AnalyticsSummary, TopItem
from app.schemas.taste_analytics import TasteAnalyticsOut

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def require_analytics(db: SessionDep, rid: RestaurantId) -> None:
    """Refuse a restaurant whose plan does not include analytics.

    ⚠️ **THE PRICING SHEET SOLD THIS FROM `marketing_3` UPWARD AND NOTHING WAS
    CHECKING.** Every restaurant could read its analytics regardless of what it
    paid for — the same gap `campaigns.require_plan` was written to close for
    marketing, in the surface next door.

    ⚠️ **AND IT TAKES SOMETHING AWAY FROM `basic_1` RESTAURANTS THAT HAVE IT
    TODAY.** That is the deliberate consequence of making the sheet true rather
    than an oversight; anyone on the cheapest plan who has been reading these
    pages stops being able to. Worth saying to them rather than letting them
    discover it.

    ⚠️ IT READS `Plan.analytics`, NOT `Plan.marketing`, even though the two
    cover the same plans today. One flag meaning two things works until a plan
    sells one without the other, and on that day the bug is a restaurant losing
    a feature it pays for.

    ⚠️ AT THE ROUTER LEVEL, so a route added later cannot forget it — the
    arrangement `/api/ultra` uses, and for the reason it gives: a convention
    decays, a dependency does not.
    """
    from app.billing.entitlements import features_for

    if not (await features_for(db, rid)).analytics:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            "Customer activity and performance analytics are included from the "
            "3-month plan upward. Your current plan does not include them.",
        )


router = APIRouter(
    prefix="/api/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_analytics)],
)


@router.get("/summary", response_model=AnalyticsSummary)
async def summary(db: SessionDep, rid: RestaurantId) -> AnalyticsSummary:
    totals = (
        await db.execute(
            select(
                func.count(Order.id),
                func.coalesce(func.sum(Order.total_paise), 0),
                func.count(Order.id).filter(Order.status == OrderStatus.new),
                func.count(Order.id).filter(Order.status == OrderStatus.completed),
            ).where(Order.restaurant_id == rid, Order.status.in_(COUNTED))
        )
    ).one()

    orders_total, revenue_paise, orders_new, orders_completed = totals
    revenue_paise = int(revenue_paise)

    # Integer division: the average is paise, and paise are indivisible.
    average = revenue_paise // orders_total if orders_total else 0

    top_rows = (
        await db.execute(
            select(
                OrderItem.name,
                func.sum(OrderItem.qty).label("qty"),
                func.sum(OrderItem.qty * OrderItem.price_paise).label("revenue"),
            )
            .join(Order, Order.id == OrderItem.order_id)
            .where(Order.restaurant_id == rid, Order.status.in_(COUNTED))
            .group_by(OrderItem.name)
            .order_by(func.sum(OrderItem.qty).desc())
            .limit(5)
        )
    ).all()

    return AnalyticsSummary(
        orders_total=orders_total,
        orders_new=orders_new,
        orders_completed=orders_completed,
        revenue_paise=revenue_paise,
        average_order_paise=average,
        top_items=[
            TopItem(name=r.name, qty=int(r.qty), revenue_paise=int(r.revenue))
            for r in top_rows
        ],
    )


# ------------------------------------------------------------ taste analytics
#
# The second reader of the graph §26 built. The first is a diner's own bot,
# through `graph.profile_for`; this one answers a different question for the
# restaurant — what their diners want, and whether the menu carries it.
#
# ⚠️ EVERY FIGURE IS COMPUTED FROM LIVE ROWS ON EVERY REQUEST, and that is a
# privacy requirement rather than a performance choice. `consent.forget()` is a
# hard delete; a cached rollup would survive it and keep a forgotten diner in
# the counts. If this gets slow the answer is the index, not a cache.


@router.get("/taste", response_model=TasteAnalyticsOut)
async def taste(db: SessionDep, rid: RestaurantId) -> TasteAnalyticsOut:
    """What this restaurant's own diners want.

    ⚠️ `enabled: false` RATHER THAN A 404. A switched-off feature is a state the
    console should explain, not an error it has to interpret — and returning the
    shape means the page renders its own empty state instead of its error one.
    """
    from app.core.config import settings
    from app.taste import analytics

    empty = TasteAnalyticsOut(
        enabled=False,
        min_cohort=settings.taste_analytics_min_cohort,
        window_days=settings.taste_window_days,
    )
    if not analytics.enabled():
        return empty

    wanted = await analytics.demand(db, rid)
    holes = await analytics.gaps(db, rid)
    dishes = await analytics.dish_concepts(db, rid)
    emerging = await analytics.emergence(db, rid)

    def concept(c):
        return {"key": c.key, "label": c.label, "node_type": c.node_type}

    return TasteAnalyticsOut(
        enabled=True,
        grid=[concept(c) for c in analytics.grid_columns(dishes)],
        min_cohort=settings.taste_analytics_min_cohort,
        window_days=settings.taste_window_days,
        # ⚠️ THE SUPPRESSED COUNT IS ZEROED HERE, NOT HIDDEN IN THE BROWSER.
        # Sending the true number with a flag beside it would put it in the
        # page source, where the floor protects nobody.
        demand=[
            {
                "concept": concept(d.concept),
                "diners": 0 if d.suppressed else d.diners,
                "avoiders": 0 if d.suppressed else d.avoiders,
                "suppressed": d.suppressed,
                "last_seen": d.last_seen,
            }
            for d in wanted[: analytics.TOP_N]
        ],
        gaps=[
            {
                "concept": concept(g.concept),
                "diners": 0 if g.suppressed else g.diners,
                "dishes": g.dishes,
                "suppressed": g.suppressed,
            }
            for g in holes[: analytics.TOP_N]
        ],
        dishes=[
            {
                "menu_item_id": row.menu_item_id,
                "name": row.name,
                "cells": [
                    {"concept": concept(c), "weight": w, "diners": n}
                    for c, w, n in row.cells
                ],
            }
            for row in dishes
        ],
        emerging=[
            {
                "concept": concept(s.concept),
                "points": [{"week": w, "diners": n} for w, n in s.points],
            }
            # ⚠️ FOUR SERIES, CAPPED. Past four the categorical palette puts
            # yellow beside orange, which fails the all-pairs separation floor —
            # see the dataviz method. A fifth line would be unreadable for a
            # colourblind reader and merely cluttered for everyone else.
            for s in emerging[:4]
        ],
    )
