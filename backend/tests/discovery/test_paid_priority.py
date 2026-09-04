"""A plan can lift a kitchen, and here is exactly how far.

⚠️ §64 WROTE DOWN "no paid placement" AS AN EXPLICIT NON-GOAL, and that non-goal
has changed: the 9- and 12-month plans sell "Priority Recommendation". What has
NOT changed is the reason the alphabetical tiebreak was removed — an unearned
advantage compounds — so the new key is bounded, and this file is the boundary.

The property that matters is one sentence: **money moves a kitchen within its
distance band and never across one.** If that ever stops holding, the 3 km
radius rule and "nothing further is ever recommended" have been sold.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.discovery import market
from app.models import Subscription, SubscriptionStatus

from tests.discovery.conftest import add_item, add_restaurant, shut_window
from tests.discovery.test_market import HERE, _at, _kitchen, _rails, _slugs

pytestmark = pytest.mark.asyncio


async def _subscribe(db, kitchen, plan_code: str, status=SubscriptionStatus.active):
    db.add(
        Subscription(
            restaurant_id=kitchen.id,
            plan_code=plan_code,
            term_months=12,
            status=status,
        )
    )
    await db.commit()


async def _page(db, seed="seed-1"):
    return await market.market(db, lat=HERE[0], lng=HERE[1], seed=seed)


async def test_a_paid_kitchen_rises_among_its_equals(db):
    """Same band, same standing, both open — the paid one goes first."""
    paid = await _kitchen(db, "paid-one", km=0.5)
    for i in range(6):
        await _kitchen(db, f"free-{i}", km=0.5)
    await _subscribe(db, paid, "growth_12")

    spine = _slugs(_rails(await _page(db))["near"])

    assert spine[0] == "paid-one", spine


async def test_it_never_crosses_a_distance_band(db):
    """⚠️ THE ONE THAT MATTERS.

    A paying kitchen 2.8 km away must not outrank a free one 400 m away. Putting
    the priority key above `_band` would sell the single property the whole
    marketplace is built on — and it would do it silently, because the page
    would still look perfectly reasonable.
    """
    far_payer = await _kitchen(db, "far-payer", km=2.8)
    near_free = await _kitchen(db, "near-free", km=0.4)
    await _subscribe(db, far_payer, "growth_12")

    spine = _slugs(_rails(await _page(db))["near"])

    assert spine.index("near-free") < spine.index("far-payer"), spine


async def test_it_never_removes_anybody(db):
    """It promotes; it does not suppress. Everyone still appears."""
    paid = await _kitchen(db, "paid-one", km=0.5)
    for i in range(4):
        await _kitchen(db, f"free-{i}", km=0.5)
    await _subscribe(db, paid, "visibility_9")

    spine = set(_slugs(_rails(await _page(db))["near"]))

    assert {"paid-one", "free-0", "free-1", "free-2", "free-3"} <= spine


async def test_a_plan_without_priority_buys_nothing(db):
    """Only the 9- and 12-month sheets promise Priority Recommendation."""
    cheap = await _kitchen(db, "cheap-plan", km=0.5)
    await _subscribe(db, cheap, "marketing_3")
    others = [await _kitchen(db, f"free-{i}", km=0.5) for i in range(6)]

    firsts = set()
    for seed in ("a", "b", "c", "d", "e", "f", "g", "h"):
        firsts.add(_slugs(_rails(await _page(db, seed))["near"])[0])

    # With no promotion in play the rotation decides, so across seeds the top
    # slot moves around rather than sticking to the subscriber.
    assert len(firsts) > 1, firsts


async def test_an_unapproved_mandate_buys_nothing(db):
    """⚠️ OTHERWISE "CHOOSE THE PLAN, NEVER APPROVE THE MANDATE" IS FREE RANKING.

    A 12-month plan sitting in `pending_mandate` has collected no money and has
    bought no placement.
    """
    pending = await _kitchen(db, "pending-payer", km=0.5)
    await _subscribe(
        db, pending, "growth_12", status=SubscriptionStatus.pending_mandate
    )
    for i in range(6):
        await _kitchen(db, f"free-{i}", km=0.5)

    firsts = set()
    for seed in ("a", "b", "c", "d", "e", "f", "g", "h"):
        firsts.add(_slugs(_rails(await _page(db, seed))["near"])[0])

    assert len(firsts) > 1, firsts


async def test_a_shut_paid_kitchen_still_loses_to_an_open_free_one(db):
    """Money sits BELOW the facts, not above them. A shut kitchen is not a
    useful recommendation however much it paid."""
    shut_opens, shut_closes = shut_window()

    shut = await _kitchen(
        db, "shut-payer", km=0.5, opens_at=shut_opens, closes_at=shut_closes
    )
    await _kitchen(db, "open-free", km=0.5)
    await _subscribe(db, shut, "growth_12")

    spine = _slugs(_rails(await _page(db))["near"])

    # Stronger than "it ranks lower": the spine rail is open kitchens, so a shut
    # one is not in it at all — money does not buy a way onto the rail, let
    # alone a position on it.
    assert spine[0] == "open-free", spine
    assert "shut-payer" not in spine, spine


# --------------------------------------------------------------- disclosure


async def test_the_page_says_a_placement_was_promoted(db):
    """⚠️ A RANKING THAT TAKES MONEY AND HIDES IT IS WHAT §64 EXISTS TO STOP."""
    paid = await _kitchen(db, "paid-one", km=0.5)
    await _kitchen(db, "free-one", km=0.5)
    await _subscribe(db, paid, "growth_12")

    rail = _rails(await _page(db))["near"]

    assert "priority placement" in rail.why, rail.why
    assert "never ahead of one closer to you" in rail.why


async def test_it_says_nothing_when_nobody_paid(db):
    """A disclosure that appears everywhere is read nowhere — and it would be a
    lie on a rail with no promoted kitchen in it."""
    await _kitchen(db, "free-one", km=0.5)
    await _kitchen(db, "free-two", km=0.5)

    rail = _rails(await _page(db))["near"]

    assert "priority placement" not in rail.why


async def test_no_rail_still_claims_nobody_pays(db):
    """That sentence was true when it was written and is not any more."""
    paid = await _kitchen(db, "paid-one", km=0.5, tags=["budget"])
    await add_item(db, paid, "cheap plate", slug="cheap-p", price_paise=9_000)
    await _subscribe(db, paid, "growth_12")

    page = await _page(db)

    for rail in page.rails:
        assert "Nobody pays" not in rail.why
        assert "Not a ranking" not in rail.why
