"""The `/dine` marketplace: who is shown, in what order, and why.

Two properties carry this feature, and neither is a normal unit test:

    THE RADIUS BINDS EVERY RECOMMENDATION   a browse band is not a pick
    EQUAL KITCHENS GET EQUAL EXPOSURE       asserted statistically, below

The second is the one that would rot silently. "Fair" is not a property of any
single response — every response is *an* order, and any order looks arbitrary
from inside. It is a property of the DISTRIBUTION over visitors, so the test
that guards it has to sample the distribution. `test_equal_kitchens_share_the_top_slot`
is that test, and the alphabetical tiebreak this feature removed fails it
outright, which is the point.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, time, timedelta

import pytest

from app.core.config import settings
from app.discovery import market
from app.models import Order

from tests.discovery.conftest import add_item, add_restaurant, shut_window

pytestmark = pytest.mark.asyncio

# The diner stands here for every test in this file.
HERE = (17.4000, 78.4000)

#: Degrees of latitude per kilometre, near enough at this latitude to place a
#: kitchen at a distance the assertions can name.
_DEG_PER_KM = 1 / 111.045


def _at(km: float) -> tuple[float, float]:
    """Coordinates roughly `km` due north of the diner."""
    return (HERE[0] + km * _DEG_PER_KM, HERE[1])


async def _kitchen(db, slug: str, *, km: float | None = 0.5, **kwargs):
    lat, lng = (None, None) if km is None else _at(km)
    kitchen = await add_restaurant(
        db, slug, slug.replace("-", " ").title(),
        latitude=lat, longitude=lng, **kwargs,
    )
    await add_item(db, kitchen, f"{slug} plate", slug=f"{slug}-p")
    return kitchen


def _rails(page: market.Market) -> dict[str, market.Rail]:
    return {rail.key: rail for rail in page.rails}


def _slugs(rail: market.Rail) -> list[str]:
    return [l.restaurant.slug for l in rail.listings]


def _recommended(page: market.Market) -> set[str]:
    """Every kitchen the page presents as a pick."""
    return {
        l.restaurant.slug
        for rail in page.rails
        if rail.is_recommendation
        for l in rail.listings
    }


# ------------------------------------------------------------------ the radius


async def test_nothing_beyond_the_radius_is_ever_recommended(db):
    """⚠️ THE RULE THE WHOLE FEATURE IS BUILT AROUND."""
    await _kitchen(db, "inside", km=1.0)
    await _kitchen(db, "edge", km=settings.discovery_radius_km - 0.2)
    await _kitchen(db, "outside", km=settings.discovery_radius_km + 1.0)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert _recommended(page) == {"inside", "edge"}


async def test_a_kitchen_past_the_radius_is_browsable_but_never_a_pick(db):
    """⚠️ THE DISTINCTION THE RULE ACTUALLY PROTECTS.

    Hiding the rest of the city from somebody in a thin neighbourhood does not
    serve them; calling it a recommendation would break the promise. So it is
    shown, under a heading that says the distance, on a rail flagged as browse.
    """
    await _kitchen(db, "inside", km=1.0)
    await _kitchen(db, "further", km=settings.discovery_radius_km + 1.0)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")
    rails = _rails(page)

    assert "further" in _slugs(rails["further"])
    assert rails["further"].is_recommendation is False
    assert "further" not in _recommended(page)
    # And the heading says the distance out loud rather than implying nearness.
    assert "km" in rails["further"].title


async def test_a_kitchen_with_no_coordinates_never_enters_a_radius_result(db):
    """⚠️ UNKNOWN IS NOT ZERO.

    A null distance read as zero would not merely sort first — it would pass a
    radius filter it has no evidence of passing, which is how an unlocated
    kitchen is presented to a diner as being around the corner.
    """
    await _kitchen(db, "located", km=1.0)
    await _kitchen(db, "nowhere", km=None)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    everywhere = {
        l.restaurant.slug for rail in page.rails for l in rail.listings
    }
    assert everywhere == {"located"}


async def test_a_closed_kitchen_ranks_below_an_open_one(db):
    """A shut kitchen is not a useful recommendation — but it is still shown.

    "Closed" and "we have no idea what their hours are" stay different
    sentences; only the first is a reason to rank below.
    """
    shut_opens, shut_closes = shut_window()
    await _kitchen(
        db, "shut", km=0.2, opens_at=shut_opens, closes_at=shut_closes
    )
    await _kitchen(db, "open", km=2.5, opens_at=time(0), closes_at=time(23, 59))

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert _slugs(_rails(page)["near"])[0] == "open"


# -------------------------------------------------------------- the fairness


async def test_equal_kitchens_share_the_top_slot(db):
    """⚠️ THE ASSERTION THAT MAKES "FAIR" MEAN SOMETHING.

    Four kitchens, identical in every fact the ranking reads: same distance
    band, all open, no support penalty. Across many visitors each should take
    the top slot about a quarter of the time.

    The alphabetical tiebreak this replaced scores 100% / 0% / 0% / 0% here —
    which is exactly what it did in production, invisibly, on every tie.
    """
    for slug in ("aaa-first", "bbb-second", "mmm-third", "zzz-fourth"):
        await _kitchen(db, slug, km=0.5)

    tops = Counter()
    trials = 400
    for n in range(trials):
        page = await market.market(db, lat=HERE[0], lng=HERE[1], seed=f"v{n}")
        tops[_slugs(_rails(page)["near"])[0]] += 1

    assert set(tops) == {"aaa-first", "bbb-second", "mmm-third", "zzz-fourth"}
    for slug, count in tops.items():
        share = count / trials
        assert 0.15 < share < 0.35, f"{slug} took the top slot {share:.0%}"


async def test_one_visitor_sees_a_stable_order(db):
    """Cards must not shuffle under a thumb mid-scroll.

    The rotation is a hash, not a shuffle, precisely so that "different per
    visitor" does not become "different per request".
    """
    for slug in ("one", "two", "three", "four"):
        await _kitchen(db, slug, km=0.5)

    first = _slugs(_rails(await market.market(db, lat=HERE[0], lng=HERE[1], seed="v"))["near"])
    again = _slugs(_rails(await market.market(db, lat=HERE[0], lng=HERE[1], seed="v"))["near"])

    assert first == again


async def test_a_seed_cannot_buy_placement(db):
    """⚠️ THE ABUSE THIS DESIGN HAS TO SURVIVE.

    A restaurant that discovers `?seed=x` puts it first has found a URL that
    reorders kitchens ALREADY TIED WITH IT. No seed may lift a kitchen over a
    nearer one, and none may drag one across a distance band.
    """
    await _kitchen(db, "closest", km=0.3)
    for n in range(4):
        await _kitchen(db, f"rival-{n}", km=2.5)

    for n in range(300):
        order = _slugs(
            _rails(await market.market(db, lat=HERE[0], lng=HERE[1], seed=f"try{n}"))["near"]
        )
        assert order[0] == "closest", f"seed try{n} displaced the nearest kitchen"


async def test_distance_is_banded_so_a_near_miss_still_gets_a_turn(db):
    """⚠️ RAW KILOMETRES ARE THEIR OWN UNFAIRNESS.

    Sorted by exact distance, the kitchen 300 m away is first for that diner
    forever and the one 700 m away is never seen. A diner cannot tell those
    apart; they can tell a walk from a ride. Inside a band the rotation decides,
    so both get their turn.
    """
    await _kitchen(db, "very-close", km=0.3)
    await _kitchen(db, "also-close", km=0.7)

    tops = Counter()
    for n in range(200):
        page = await market.market(db, lat=HERE[0], lng=HERE[1], seed=f"v{n}")
        tops[_slugs(_rails(page)["near"])[0]] += 1

    assert set(tops) == {"very-close", "also-close"}
    assert min(tops.values()) / 200 > 0.25


async def test_no_kitchen_can_occupy_the_whole_page(db):
    """A kitchen that is near, new, cheap, veg and open would otherwise appear
    on five rails and read as the only choice in the neighbourhood."""
    everything = await _kitchen(db, "does-it-all", km=0.5)
    everything.created_at = datetime.now(UTC)
    await db.commit()
    # Enough neighbours that the other rails have something else to show.
    for n in range(4):
        await _kitchen(db, f"other-{n}", km=1.0)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    appearances = sum(
        1 for rail in page.rails if "does-it-all" in _slugs(rail)
    )
    assert appearances <= market.MAX_RAILS_PER_KITCHEN


# ------------------------------------------------------------- the new ring


async def test_the_new_rail_reaches_a_kitchen_the_spine_did_not(db):
    """⚠️ WHAT THE BOUNDED LIFT IS ACTUALLY FOR.

    A new kitchen already sitting on "Near you" is findable, and repeating it
    under a second heading is noise rather than help. The lift earns its place
    when a kitchen would otherwise be BELOW the fold — here, one that is shut
    right now, which the spine ranks under everything open.
    """
    for n in range(3):
        established = await _kitchen(
            db, f"established-{n}", km=1.0,
            opens_at=time(0), closes_at=time(23, 59),
        )
        established.created_at = datetime.now(UTC) - timedelta(
            days=settings.discovery_new_days + 5
        )
    fresh_opens, fresh_closes = shut_window()
    fresh = await _kitchen(
        db, "just-opened", km=1.0, opens_at=fresh_opens, closes_at=fresh_closes
    )
    fresh.created_at = datetime.now(UTC) - timedelta(days=2)
    await db.commit()

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert _slugs(_rails(page)["new"]) == ["just-opened"]


async def test_an_established_kitchen_never_gets_the_new_rail(db):
    """⚠️ THE LIFT EXPIRES. One that never did would be the permanent thumb on
    the scale this whole ranking exists to remove."""
    for n in range(3):
        old = await _kitchen(
            db, f"established-{n}", km=1.0,
            opens_at=time(0), closes_at=time(23, 59),
        )
        old.created_at = datetime.now(UTC) - timedelta(
            days=settings.discovery_new_days + 5
        )
    shut = await _kitchen(
        db, "shut-and-old", km=1.0, opens_at=time(3), closes_at=time(4)
    )
    shut.created_at = datetime.now(UTC) - timedelta(
        days=settings.discovery_new_days + 5
    )
    await db.commit()

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert "new" not in _rails(page)


# ---------------------------------------------------------- the meal windows


def test_the_clock_is_cut_into_five():
    assert market.meal_window(time(7, 30)) == "breakfast"
    assert market.meal_window(time(13, 0)) == "lunch"
    assert market.meal_window(time(16, 30)) == "snacks"
    assert market.meal_window(time(20, 0)) == "dinner"
    assert market.meal_window(time(1, 30)) == market.LATE_NIGHT
    # Half-open, so a boundary belongs to exactly one window.
    assert market.meal_window(time(11, 0)) == "lunch"


def test_a_kitchen_is_read_by_its_own_words():
    assert "breakfast" in market._windows_for([], ["Tiffin", "Chai & Coffee"])
    assert "dinner" in market._windows_for(["kebabs"], ["Charcoal Kebabs"])


def test_a_kitchen_that_matches_no_window_is_in_every_window():
    """⚠️ UNKNOWN MEANS "NO OPINION", NEVER "EXCLUDE".

    A kitchen whose only section is "Extras" matches no keyword. Dropping it from
    the page for the eighteen hours a day it matches nothing would be a ranking
    decision made by an incomplete word list rather than by anything true about
    the restaurant — and it is what makes shipping a closed vocabulary safe.
    """
    silent = market._windows_for([], ["Extras", "Sides"])
    assert silent == frozenset()

    listing = object.__new__(market.Listing)
    object.__setattr__(listing, "windows", silent)
    for window in ("breakfast", "lunch", "snacks", "dinner", market.LATE_NIGHT):
        assert market._in_window(listing, window)


# ------------------------------------------------------------ no coordinates


async def test_without_a_location_nothing_is_a_recommendation(db):
    """⚠️ A RECOMMENDATION THIS PRODUCT CANNOT PLACE INSIDE THE RADIUS IS NOT
    ONE IT IS ALLOWED TO MAKE. The visitor still gets a page — a blank screen
    for everybody who taps Block is a worse answer than an honest browse.
    """
    await _kitchen(db, "somewhere", km=1.0)
    await _kitchen(db, "elsewhere", km=40.0)

    page = await market.market(db, seed="s")

    assert page.located is False
    assert _recommended(page) == set()
    assert set(_slugs(_rails(page)["city"])) == {"somewhere", "elsewhere"}


async def _order(db, restaurant, *, n: int, demo: bool = False):
    for i in range(n):
        db.add(
            Order(
                restaurant_id=restaurant.id,
                code=f"{restaurant.slug[:4]}{i:04d}",
                diner_wa_id="919000000000",
                subtotal_paise=20000,
                tax_paise=1000,
                delivery_paise=0,
                total_paise=21000,
                is_demo=demo,
            )
        )
    await db.commit()


async def test_popularity_is_bucketed_rather_than_ranked(db):
    """⚠️ THE RICH-GET-RICHER DYNAMIC, REFUSED.

    Ordering by raw order volume means the busiest kitchen wins the top slot,
    the top slot makes it busier, and a kitchen that opened last month can never
    catch up however good it is. Three coarse buckets and a rotation inside each
    keeps it a signal instead of a ratchet: 400 orders and 40 orders sit
    together and take turns.
    """
    busy = await _kitchen(db, "very-busy", km=1.0)
    steady = await _kitchen(db, "fairly-busy", km=1.0)
    await _order(db, busy, n=60)
    await _order(db, steady, n=30)

    buckets = await market._popularity(db, [busy.id, steady.id])
    assert buckets[busy.id] == buckets[steady.id]

    tops = Counter()
    for n in range(200):
        page = await market.market(db, seed=f"v{n}")
        tops[_slugs(_rails(page)["city"])[0]] += 1
    assert set(tops) == {"very-busy", "fairly-busy"}


async def test_demo_orders_do_not_buy_a_bucket(db):
    """A seeded fixture must not out-rank a real business."""
    seeded = await _kitchen(db, "demo-kitchen", km=1.0)
    await _order(db, seeded, n=100, demo=True)

    assert await market._popularity(db, [seeded.id]) == {}


# --------------------------------------------------------------- disclosure


async def test_every_rail_can_explain_itself(db):
    """⚠️ FAIRNESS THAT CANNOT BE INSPECTED IS A CLAIM, NOT A PROPERTY.

    The sentence ships with the rail rather than living in the frontend, so it
    cannot drift away from the code that did the ranking.
    """
    await _kitchen(db, "somewhere", km=1.0)
    await _kitchen(db, "further-out", km=settings.discovery_radius_km + 1)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert page.rails
    for rail in page.rails:
        assert rail.why.strip(), f"{rail.key} cannot say why"
        assert rail.why.endswith("."), f"{rail.key} is not a sentence"


# ------------------------------------------------------------- the far band


async def test_the_far_rail_is_the_city_not_the_corners_of_a_box(db):
    """⚠️ A BOX IS BIGGER THAN THE CIRCLE INSIDE IT.

    Candidates are found with a bounding-box prefilter, and a box drawn at the
    browse distance admits a scatter of kitchens past it through its corners and
    nothing else. Searching at that width made "Further afield" show whichever
    kitchens happened to fall in a corner — one of five, in the live check —
    while presenting itself as the rest of the city. `discovery_reach_km` is
    what makes the rail mean what it says.
    """
    await _kitchen(db, "near-one", km=1.0)
    for n, km in enumerate((8.0, 11.0, 14.0)):
        await _kitchen(db, f"far-{n}", km=km)

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    assert set(_slugs(_rails(page)["far"])) == {"far-0", "far-1", "far-2"}


async def test_a_rail_that_adds_nothing_new_is_dropped(db):
    """⚠️ THE THIN-NEIGHBOURHOOD CASE, WHICH IS THE COMMON ONE AT LAUNCH.

    With two kitchens in range, "Near you", "New on NOKVO" and "Under ₹200" are
    the same two cards three times over — which reads as a bug rather than as a
    small neighbourhood.
    """
    for slug in ("only-one", "only-two"):
        kitchen = await _kitchen(db, slug, km=1.0)
        kitchen.created_at = datetime.now(UTC)
    await db.commit()

    page = await market.market(db, lat=HERE[0], lng=HERE[1], seed="s")

    recommendation_rails = [r for r in page.rails if r.is_recommendation]
    assert len(recommendation_rails) == 1
    assert recommendation_rails[0].key == "near"
