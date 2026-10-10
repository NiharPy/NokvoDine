"""`GET /api/analytics/summary` — the console's figures.

Written because there were none, and the absence had already cost something:
`COUNTED` was a literal `(new, completed)` from before README §27 added
`preparing` and `out_for_delivery`, so every order in the kitchen fell out of
revenue, the order count and the top-items list, and nothing failed.

The tenant dependency is overridden here. Who may read these numbers is the
auth boundary's business; this file is about whether the numbers are right.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.analytics import router as analytics_router
from app.core.db import get_session
from app.core.tenancy import current_restaurant_id
from app.models.order import COUNTED, LIFECYCLE, NOT_PLACED, OrderStatus

from .test_popular import place


@pytest_asyncio.fixture
async def api(db, restaurant):
    """⚠️ THE RESTAURANT NEEDS A PLAN THAT BUYS ANALYTICS, and saying so is the
    point rather than a chore. `/api/analytics` is gated on `Plan.analytics`
    from the 3-month plan upward, so a fixture with no subscription now gets a
    402 — which is what a `basic_1` restaurant gets, and what the test directly
    below pins."""
    from fastapi import FastAPI

    from app.models.subscription import Subscription, SubscriptionStatus

    db.add(
        Subscription(
            restaurant_id=restaurant.id,
            plan_code="reminders_6",
            term_months=6,
            status=SubscriptionStatus.active,
        )
    )
    await db.commit()

    app = FastAPI()
    app.include_router(analytics_router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_restaurant_id] = lambda: restaurant.id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


def test_counted_is_derived_from_the_enum_not_listed(): 
    """The property that makes the 2026-08-18 regression unrepeatable.

    A literal tuple cannot notice a state added later; this one is every member
    except `cancelled`, so inserting one into `OrderStatus` includes it here by
    construction rather than by somebody remembering.
    """
    assert set(COUNTED) == set(OrderStatus) - {OrderStatus.cancelled} - NOT_PLACED
    assert OrderStatus.preparing in COUNTED
    assert OrderStatus.out_for_delivery in COUNTED
    # ⚠️ EVERY KITCHEN STATE COUNTS, WHICH IS THE ORIGINAL PROPERTY.
    assert set(LIFECYCLE) <= set(COUNTED)


def test_an_unpaid_order_is_not_revenue():
    """⚠️ THE SAME BUG, POINTING THE OTHER WAY.

    `COUNTED` used to mean "not cancelled", which was true while every state was
    a real order. `pending_payment` is not one — it is a cart abandoned at the
    payment page, and there are far more of those than there are orders. Left in
    the derivation it would have booked every abandonment as revenue.
    """
    assert OrderStatus.pending_payment not in COUNTED
    assert OrderStatus.pending_payment not in LIFECYCLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [OrderStatus.new, OrderStatus.preparing, OrderStatus.out_for_delivery,
     OrderStatus.completed],
)
async def test_an_order_in_the_kitchen_is_money_the_restaurant_expects(
    api, db, restaurant, menu, status
):
    """The bug itself: `preparing` revenue was simply missing from the console."""
    order = await place(db, restaurant, [(menu["coke"], 2)], status=status)
    order.total_paise = 12345
    await db.commit()

    body = (await api.get("/api/analytics/summary")).json()

    assert body["orders_total"] == 1
    assert body["revenue_paise"] == 12345
    assert body["top_items"][0]["name"] == "Coke"
    assert body["top_items"][0]["qty"] == 2


@pytest.mark.asyncio
async def test_a_cancelled_order_is_counted_nowhere(api, db, restaurant, menu):
    order = await place(
        db, restaurant, [(menu["coke"], 9)], status=OrderStatus.cancelled
    )
    order.total_paise = 99999
    await db.commit()

    body = (await api.get("/api/analytics/summary")).json()

    assert body["orders_total"] == 0
    assert body["revenue_paise"] == 0
    assert body["top_items"] == []


@pytest.mark.asyncio
async def test_the_average_is_integer_paise(api, db, restaurant, menu):
    """Paise are indivisible, and an average that isn't one is a float bug."""
    for total in (10001, 10000):
        order = await place(db, restaurant, [(menu["coke"], 1)])
        order.total_paise = total
        await db.commit()

    body = (await api.get("/api/analytics/summary")).json()

    assert body["average_order_paise"] == 10000


@pytest.mark.asyncio
async def test_top_items_group_by_name_so_history_survives_a_delisting(
    api, db, restaurant, menu
):
    """The opposite choice from `/api/diner/popular`, and deliberately.

    This is a revenue report: a dish that sold ₹40,000 last month still earned
    it after the menu item was deleted, so it groups the snapshot on
    `OrderItem`. The diner-facing list groups by `menu_items.id` instead,
    because every row there has to be a dish that can still be ordered.
    """
    await place(db, restaurant, [(None, 4)])

    body = (await api.get("/api/analytics/summary")).json()

    assert body["top_items"][0]["name"] == "Delisted Dish"
    assert body["top_items"][0]["qty"] == 4


# ------------------------------------------------------------- the plan gate
#
# ⚠️ THE PRICING SHEET SOLD ANALYTICS FROM THE 3-MONTH PLAN UPWARD AND NOTHING
# WAS CHECKING — the same gap `campaigns.require_plan` closed for marketing, in
# the surface next door. Hiding the console tab would not have been a gate: the
# data was one URL away.


async def _client(db, restaurant, plan_code: str | None):
    from fastapi import FastAPI

    from app.models.subscription import Subscription, SubscriptionStatus

    if plan_code is not None:
        db.add(
            Subscription(
                restaurant_id=restaurant.id,
                plan_code=plan_code,
                term_months=1,
                status=SubscriptionStatus.active,
            )
        )
        await db.commit()

    app = FastAPI()
    app.include_router(analytics_router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_restaurant_id] = lambda: restaurant.id
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def test_the_cheapest_plan_cannot_read_analytics(db, restaurant):
    async with await _client(db, restaurant, "basic_1") as client:
        answer = await client.get("/api/analytics/summary")

    assert answer.status_code == 402
    assert "3-month plan" in answer.json()["detail"]


async def test_no_subscription_at_all_cannot_read_analytics(db, restaurant):
    """⚠️ AN ABSENT SUBSCRIPTION IS A REFUSAL, NOT A PASS — `require_plan`'s
    existing rule. `basic_1` is the cheapest real plan, so a restaurant with no
    row has bought less than that, and failing open would make the gate
    decorative for exactly the accounts most likely to be mid-onboarding."""
    async with await _client(db, restaurant, None) as client:
        answer = await client.get("/api/analytics/summary")

    assert answer.status_code == 402


async def test_a_trialling_restaurant_cannot_read_analytics(db, restaurant):
    """⚠️ **REVERSED BY §214, AND IT IS THE POINT OF §214.** A trial used to
    carry `reminders_6`, so analytics followed for the week; it now carries
    `basic_1`, which does not include them.

    Driven through the plan code rather than through `status`, because that is
    how the gate works: `features_for` reads `plan_code` and never asks whether
    a trial exists. A trial is "the kitchen is serving", not "the kitchen has
    bought the analytics pages" — two facts the gate keeps separate.
    """
    from app.billing.trial import TRIAL_PLAN_CODE

    async with await _client(db, restaurant, TRIAL_PLAN_CODE) as client:
        answer = await client.get("/api/analytics/summary")

    assert answer.status_code == 402
