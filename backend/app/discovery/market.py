"""The marketplace behind `/dine` — which kitchens a visitor is shown, in what
order, and why.

`app/discovery/query.py` answers "what did this diner ask for". This module
answers the question that comes BEFORE it: a diner who has not asked for
anything yet, and needs something to look at.

⚠️ THIS SURFACE HAS NO USER, AND THAT IS DELIBERATE. `app/chat/api.py:79` and
README §33: `/dine` takes no phone number, ever, and the model is instructed
never to ask for an address. The taste graph is keyed on `wa_id`, so it cannot
personalise this page — there is nothing to personalise against, and inventing
an identity here would undo the thing §33 exists to protect.

So "different for each visitor" is built entirely from signals that carry no
identity: where they are, what time it is where the kitchen is, whether it is
open, and a rotation seed their own browser made up for this visit and will
forget when the tab closes.

⚠️ WHAT THIS REPLACES. Every ranking in `app/api/discovery.py` used to end with
`r.name.lower()` — the alphabet as the final tiebreak, on the busiest read path
in the product. That is not neutral: "Amma's Tiffin Room" outranked "Wrap
District" for every diner on every tie, forever, and it got worse as kitchens
were added. Nobody chose it; a sort needs a deterministic last key and the
alphabet was the one to hand.

THE RULE THAT REPLACES IT, in one line: **tier on facts, rotate inside the
tier.** A kitchen's tier comes from distance band, whether it is open and its
support standing — facts, none of them a judgement or a purchase. Its position
INSIDE the tier comes from a hash of the visitor's seed. Two kitchens of equal
standing at equal distance therefore get equal expected top placement across
the population, which is what "fair" has to mean if it is to mean anything
testable. `tests/discovery/test_market.py` asserts it statistically.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from math import cos, radians

from sqlalchemy import Integer, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.geo import distance_km
from app.models import MenuCategory, MenuItem, Order, Restaurant
from app.orders.admission import local_now
from app.support import service as support

# ---------------------------------------------------------------- meal windows

#: The clock, cut into the five ways people eat. In the RESTAURANT's timezone,
#: not the server's — `local_now` already does this for `_open_now` and the two
#: must not disagree about what hour it is.
#:
#: Half-open [start, end), so 11:00 is lunch rather than both. Late night wraps
#: midnight and is handled as the fallthrough rather than with a second range,
#: because a range that wraps is the kind of condition people get wrong once.
MEAL_WINDOWS: tuple[tuple[str, time, time], ...] = (
    ("breakfast", time(6), time(11)),
    ("lunch", time(11), time(15)),
    ("snacks", time(15), time(18)),
    ("dinner", time(18), time(23)),
)
LATE_NIGHT = "late night"

#: What a kitchen has to say about itself to belong to a window.
#:
#: ⚠️ A CLOSED MAP, NOT A GROWING REGEX — the same discipline as `STOPWORDS` in
#: `app/discovery/query.py` and the taste vocabulary in §26. Every entry is a
#: word that decides whether a restaurant is shown at 8am, so it is data
#: somebody can read and argue with, and it is exhaustively testable.
#:
#: Matched against the kitchen's own `tags` and the titles of its menu
#: categories — never against dish names, which are too many and too specific
#: ("Midnight Biryani" is a dish, not a business that opens at midnight).
WINDOW_WORDS: dict[str, frozenset[str]] = {
    "breakfast": frozenset(
        """breakfast tiffin tiffins idli dosa vada upma poha paratha
        chai coffee bakes bakery bread bun brunch morning""".split()
    ),
    "lunch": frozenset(
        """lunch thali thalis meals meal plate plates rice curries curry
        biryani bowls combo canteen mess afternoon""".split()
    ),
    "snacks": frozenset(
        """snacks snack chaat samosa pakoda puff sweets sweet dessert
        desserts bakes cakes chai coffee juice juices shakes cold press
        small plates starters evening tea""".split()
    ),
    "dinner": frozenset(
        """dinner mains main course curries curry biryani kebab kebabs
        tandoor grill charcoal noodles pasta pizza seafood thali thalis
        rolls wraps""".split()
    ),
    LATE_NIGHT: frozenset(
        """late night midnight shawarma rolls wraps kebab kebabs biryani
        noodles fried chicken burgers pizza tea chai""".split()
    ),
}


# ------------------------------------------------------------------- the shape


@dataclass(frozen=True, slots=True)
class Listing:
    """One kitchen as the marketplace knows it, before it becomes a card."""

    restaurant: Restaurant
    distance_km: float | None
    open_now: bool | None
    cover_image_url: str | None
    dish_photo_url: str | None
    from_paise: int | None
    veg_only: bool
    windows: frozenset[str]
    is_new: bool
    popularity: int  # a BUCKET, 0-2. Never an order count. See `_popularity`.
    penalty: int
    #: ⚠️ THIS KITCHEN PAID FOR PLACEMENT. True only where an ACTIVE
    #: subscription names a plan whose sheet promises "Priority Recommendation"
    #: — the 9 and 12 month terms. `Subscription.has_priority` requires the
    #: mandate to be live, so "choose the plan, never approve the mandate" is
    #: not a way to buy ranking for free.
    promoted: bool = False


@dataclass(frozen=True, slots=True)
class Rail:
    """A row on the page: a heading, a reason, and the kitchens in it."""

    key: str
    title: str
    #: What put these kitchens here and in what order, in one sentence.
    #: Rendered behind "Why these?" — fairness that cannot be inspected is a
    #: claim rather than a property.
    why: str
    #: ⚠️ False for every browse band. The radius rule binds what the page CALLS
    #: A PICK; a band labelled "a bit further" is browsing and must never be
    #: presented, counted or logged as a recommendation.
    is_recommendation: bool
    listings: tuple[Listing, ...]


@dataclass(frozen=True, slots=True)
class Market:
    rails: tuple[Rail, ...]
    #: Echoed back so the page can say "within 3 km" without hardcoding it.
    radius_km: float
    browse_km: float
    #: Which meal window the rails were built for, so the heading can say it.
    window: str
    #: False when the visitor gave no coordinates — the page is browsing the
    #: city, and nothing on it is a recommendation.
    located: bool


# ------------------------------------------------------------------- fairness


def _rotation_key(seed: str, restaurant: int | str) -> str:
    """Where this kitchen sits inside its tier, for this visitor.

    ⚠️ THE WHOLE FAIRNESS MECHANISM IS THIS FUNCTION. A hash of (seed, id) is
    uniform over restaurants and stable for one seed, which is exactly the pair
    of properties the ordering needs: every kitchen in a tier has the same
    chance of the top slot across the population, and no kitchen moves under a
    diner's thumb while they are scrolling.

    ⚠️ IT CANNOT BUY PLACEMENT. The seed decides order WITHIN a tier and nothing
    else, so a restaurant that discovers `?seed=42` puts it first has found a
    URL that reorders kitchens already tied with it. It cannot cross a distance
    band, outrank a closer kitchen, or escape a support penalty.

    Takes an id or a slug — whichever identifies the kitchen where it is called
    from — because both are stable and neither is guessable in a useful way.

    blake2b rather than `hash()`: Python's string hash is salted per process, so
    two workers would disagree about the same visitor's page.
    """
    digest = hashlib.blake2b(f"{seed}:{restaurant}".encode(), digest_size=8)
    return digest.hexdigest()


def rotate(listings: list[Listing], seed: str) -> list[Listing]:
    """Order a set of EQUAL-STANDING kitchens for this visitor.

    Callers must have tiered first — this deliberately knows nothing about
    distance, hours or standing, so it can never be the thing that quietly
    reintroduces a ranking.
    """
    return sorted(
        listings, key=lambda l: _rotation_key(seed, l.restaurant.id)
    )


def _tiered(listings: list[Listing], seed: str) -> list[Listing]:
    """The house ranking: facts first, then what was paid for, then rotation.

    Read top to bottom, this is the entire ordering policy of the marketplace:

        1. open now            a shut kitchen is not a useful recommendation
        2. support standing    §59, reused — bounded at 2, reversible
        3. distance BAND       not raw km; see `_band`
        4. PAID PRIORITY       within the band only; see below
        5. the rotation        everything genuinely tied, spread fairly

    ⚠️ THIS SAID "THERE IS NO FIFTH KEY", AND THAT IS NO LONGER TRUE. §64 wrote
    down "no paid placement" as an explicit non-goal and removed an alphabetical
    tiebreak precisely because an unearned advantage compounds. The 9- and
    12-month plans sell "Priority Recommendation", so the non-goal changed. What
    has NOT changed is why the old key was removed, so the new one is bounded by
    three properties that keep it honest:

      * ⚠️ **IT SITS BELOW `_band`, NEVER ABOVE IT.** Money moves a kitchen
        WITHIN its distance band and never across one. A paying restaurant 2.8km
        away still cannot outrank a free one 400m away, the 3km radius rule
        still binds, and "nothing further is ever recommended" still holds.
        Putting this key above `_band` would sell the one property the
        marketplace is actually built on.
      * **It promotes, it never suppresses.** Nothing is removed from the
        results and no cap is applied; a promoted kitchen rises past ties, and
        the kitchens it passes are still all there.
      * ⚠️ **THE PAGE SAYS SO.** `Rail.why` — the "Why these?" text §64 added so
        that fairness could be inspected rather than claimed — now names the
        promotion wherever a promoted kitchen can appear. A ranking that takes
        money and hides it is the exact thing §64 was built to prevent; the
        disclosure is what makes taking the money honest.
    """
    return sorted(
        listings,
        key=lambda l: (
            0 if l.open_now is not False else 1,
            l.penalty,
            _band(l.distance_km),
            0 if l.promoted else 1,
            _rotation_key(seed, l.restaurant.id),
        ),
    )


def _band(km: float | None) -> int:
    """Which distance band a kitchen is in. 0 is nearest; unknown sorts last.

    ⚠️ BANDED RATHER THAN SORTED RAW, and this is a fairness decision as much as
    a usability one. Sorting by exact kilometres means the kitchen 300 m away is
    first for that diner forever and the one at 2.9 km is never seen at all. A
    diner cannot tell 300 m from 600 m; they can tell a walk from a ride. Inside
    a band the rotation decides, so both kitchens get their turn.
    """
    if km is None:
        # Same rule as everywhere else that touches `distance_km`: unknown
        # sorts LAST and is never read as zero.
        return 9
    if km <= 1.0:
        return 0
    if km <= 2.0:
        return 1
    if km <= settings.discovery_radius_km:
        return 2
    if km <= settings.discovery_browse_km:
        return 3
    return 4


# ------------------------------------------------------------------- the query


def _bounding_box(lat: float, lng: float, km: float) -> tuple[float, float, float, float]:
    """The lat/lng rectangle that contains every point within `km`.

    ⚠️ A PREFILTER, NEVER THE ANSWER. A box is larger than the circle it
    contains, so its corners hold kitchens up to ~41% further away than the
    radius; `distance_km` is what actually decides. The box exists so the
    database can use `ix_restaurants_coords` instead of handing every restaurant
    on the platform to Python on a page load.

    Postgres could do this properly with PostGIS and Postgres alone could do it
    with `earthdistance`. Neither is available to the SQLite the offline suite
    runs on, and a query path that only exists in production is one nothing
    tests.
    """
    d_lat = km / 111.045
    # Longitude degrees shrink towards the poles. Clamped because at a pole the
    # cosine goes to zero and the box would widen to the whole planet — which is
    # correct, and also not something to divide by.
    shrink = max(cos(radians(lat)), 0.01)
    d_lng = km / (111.045 * shrink)
    return (lat - d_lat, lat + d_lat, lng - d_lng, lng + d_lng)


def _candidates(lat: float | None, lng: float | None, km: float) -> Select:
    """Restaurants worth measuring."""
    stmt = select(Restaurant).where(Restaurant.accepts_orders.is_(True))
    if lat is None or lng is None:
        return stmt

    south, north, west, east = _bounding_box(lat, lng, km)
    return stmt.where(
        # ⚠️ NOT NULL IS PART OF THE FILTER, not an optimisation. A kitchen with
        # no coordinates has no distance, and `distance_km`'s docstring is
        # explicit that a missing input must never be read as zero — which is
        # exactly what "nearest first" would do with it. It stays visible in
        # search, where distance is optional.
        Restaurant.latitude.is_not(None),
        Restaurant.longitude.is_not(None),
        Restaurant.latitude.between(south, north),
        Restaurant.longitude.between(west, east),
    )


async def _popularity(
    db: AsyncSession, restaurant_ids: list[int], *, now: datetime | None = None
) -> dict[int, int]:
    """A COARSE BUCKET per restaurant, 0-2. Never an order count.

    ⚠️ BUCKETED, NEVER SORTED, and that is the difference between a signal and a
    ratchet. Ordering a rail by raw order volume is the rich-get-richer dynamic
    the rest of this module exists to remove: the busiest kitchen wins the top
    slot, the top slot makes it busier, and a kitchen that opened last month can
    never catch up no matter how good it is.

    Three buckets, and the rotation decides inside each one. A kitchen with 400
    orders and one with 40 sit in the same bucket and take turns.

    Demo orders are excluded — a seeded fixture must not out-rank a real
    business — and so is anything older than the window, so the signal reflects
    the kitchen now rather than the one it was a year ago.
    """
    if not restaurant_ids:
        return {}

    since = (now or datetime.now(UTC)) - timedelta(
        days=settings.discovery_popular_window_days
    )
    rows = (
        await db.execute(
            select(Order.restaurant_id, func.count())
            .where(
                Order.restaurant_id.in_(restaurant_ids),
                Order.is_demo.is_(False),
                Order.created_at >= since,
            )
            .group_by(Order.restaurant_id)
        )
    ).all()

    # Fixed thresholds rather than quantiles over the candidate set: quantiles
    # would mean a kitchen's bucket changed with WHO ELSE was nearby, so the
    # same restaurant could be "popular" on one diner's screen and not on
    # another's with nothing about it having changed.
    return {
        rid: 2 if count >= 25 else 1 if count >= 5 else 0
        for rid, count in rows
    }


# ------------------------------------------------------------------- assembly


def meal_window(local: time) -> str:
    """Which of the five ways people eat it currently is."""
    for name, start, end in MEAL_WINDOWS:
        if start <= local < end:
            return name
    return LATE_NIGHT


def _windows_for(tags: list[str], categories: list[str]) -> frozenset[str]:
    """Which meal windows this kitchen belongs to.

    ⚠️ AN EMPTY RESULT MEANS "NO OPINION", AND THE CALLER READS IT AS "ALL".
    A biryani house whose only category is "Dum Biryani" matches dinner and
    lunch here but a kitchen described only as "Bowls" matches nothing — and
    disappearing from the page for the eighteen hours a day it matches nothing
    would be a ranking decision made by an incomplete keyword list rather than
    by anything true about the restaurant. Unknown never means excluded; that
    rule is why this is safe to ship with a closed vocabulary.
    """
    words = {
        word
        for phrase in [*tags, *categories]
        for word in str(phrase).lower().replace("&", " ").split()
    }
    return frozenset(
        name for name, vocabulary in WINDOW_WORDS.items() if words & vocabulary
    )


def _in_window(listing: Listing, window: str) -> bool:
    return not listing.windows or window in listing.windows


async def _listings(
    db: AsyncSession,
    *,
    lat: float | None,
    lng: float | None,
    now: datetime | None,
) -> list[Listing]:
    """Every candidate kitchen, measured and annotated. Four queries, total."""
    from app.api.discovery import _open_now  # circular at module scope

    # ⚠️ `discovery_reach_km`, NOT `discovery_browse_km`. See that setting: a
    # box drawn at the browse distance admits only a corner-scatter of the
    # kitchens beyond it, and the "further afield" rail would present that
    # accident as the rest of the city.
    reach = settings.discovery_reach_km if lat is not None else 0.0
    restaurants = list(
        (await db.execute(_candidates(lat, lng, reach))).scalars().all()
    )
    if not restaurants:
        return []

    ids = [r.id for r in restaurants]
    penalties = await support.penalties_for(db, ids, now=now)
    popularity = await _popularity(db, ids, now=now)
    promoted = await _promoted(db, ids)

    # Menu facts for every candidate in ONE grouped query rather than one per
    # kitchen. This runs on a public page load; a per-restaurant lookup here is
    # how a marketplace becomes the slowest screen in the product.
    menu_rows = (
        await db.execute(
            select(
                MenuItem.restaurant_id,
                func.min(MenuItem.price_paise),
                # MIN over a boolean is 1 only when EVERY dish is veg,
                # which is exactly what "pure veg" has to mean. Cast because
                # SQLite will not aggregate a boolean.
                func.min(MenuItem.veg.cast(Integer)),
                # MIN skips NULLs, so this is the first dish photo that exists
                # — alphabetical, therefore arbitrary, but deterministic, and a
                # card only needs one.
                func.min(MenuItem.image_url),
            )
            .where(
                MenuItem.restaurant_id.in_(ids),
                MenuItem.available.is_(True),
            )
            .group_by(MenuItem.restaurant_id)
        )
    ).all()
    menu = {
        rid: (cheapest, bool(all_veg), photo)
        for rid, cheapest, all_veg, photo in menu_rows
    }

    category_rows = (
        await db.execute(
            select(MenuCategory.restaurant_id, MenuCategory.title).where(
                MenuCategory.restaurant_id.in_(ids)
            )
        )
    ).all()
    categories: dict[int, list[str]] = {}
    for rid, title in category_rows:
        categories.setdefault(rid, []).append(title)

    fresh_after = (now or datetime.now(UTC)) - timedelta(
        days=settings.discovery_new_days
    )

    listings = []
    for restaurant in restaurants:
        cheapest, veg_only, photo = menu.get(restaurant.id, (None, False, None))
        created = restaurant.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        listings.append(
            Listing(
                restaurant=restaurant,
                distance_km=distance_km(
                    lat, lng, restaurant.latitude, restaurant.longitude
                ),
                open_now=_open_now(restaurant),
                cover_image_url=restaurant.cover_image_url,
                dish_photo_url=photo,
                from_paise=cheapest,
                veg_only=veg_only,
                windows=_windows_for(
                    list(restaurant.tags or []), categories.get(restaurant.id, [])
                ),
                is_new=created is not None and created >= fresh_after,
                popularity=popularity.get(restaurant.id, 0),
                penalty=penalties.get(restaurant.id, 0),
                promoted=restaurant.id in promoted,
            )
        )
    return listings


async def _promoted(db: AsyncSession, ids: list[int]) -> set[int]:
    """Which of these kitchens bought a promoted placement.

    ⚠️ `active`, NOT MERELY SUBSCRIBED. A 12-month plan whose UPI mandate was
    never approved has bought nothing yet — otherwise "select the plan, never
    approve the mandate" would be a way to buy ranking for free. The status is
    filtered in SQL rather than in Python so a restaurant in `pending_mandate`
    or `past_due` never reaches the sort at all.

    One query for the whole page, like every other annotation here. A
    per-restaurant lookup on a public page load is how a marketplace becomes the
    slowest screen in the product.
    """
    if not ids:
        return set()

    from app.models import Subscription, SubscriptionStatus
    from app.models.plan import BY_CODE

    paying = [code for code, plan in BY_CODE.items() if plan.priority]
    if not paying:
        return set()

    rows = await db.execute(
        select(Subscription.restaurant_id).where(
            Subscription.restaurant_id.in_(ids),
            Subscription.plan_code.in_(paying),
            Subscription.status == SubscriptionStatus.active,
        )
    )
    return set(rows.scalars().all())


# --------------------------------------------------------------------- rails

#: ⚠️ NO KITCHEN MAY OWN THE PAGE. A restaurant that is near, new, cheap, veg
#: and open would otherwise appear in five rails and read as the only choice
#: available. Two is enough to be discoverable and few enough to leave room.
MAX_RAILS_PER_KITCHEN = 2

UNDER_PAISE = 20_000  # ₹200, the "cheap dinner" line a diner actually uses.


def _budget(listing: Listing) -> bool:
    return listing.from_paise is not None and listing.from_paise <= UNDER_PAISE


#: Appended to a rail's "Why these?" when a paid placement is actually in it.
#:
#: ⚠️ SAID ONLY WHEN IT IS TRUE, which is why this is a function of the rail's
#: contents rather than a fixed sentence on every rail. A disclosure that
#: appears everywhere is read nowhere, and it would also be a lie on the rails
#: that contain no promoted kitchen at all.
PROMOTED_NOTE = (
    " One or more of these has a plan that includes priority placement — that "
    "moves a kitchen up among others the same distance away, never ahead of one "
    "closer to you."
)


def _disclose(why: str, listings: tuple[Listing, ...]) -> str:
    """The rail's reason, plus the paid-placement note if one applies.

    ⚠️ §64 ADDED "Why these?" SO THAT FAIRNESS COULD BE INSPECTED RATHER THAN
    CLAIMED, and then wrote down "no paid placement" as a non-goal. The non-goal
    changed when the 9- and 12-month plans began selling Priority
    Recommendation; the inspectability did not. A ranking that takes money and
    does not say so is precisely what that text was built to prevent.
    """
    return why + PROMOTED_NOTE if any(l.promoted for l in listings) else why


async def market(
    db: AsyncSession,
    *,
    lat: float | None = None,
    lng: float | None = None,
    seed: str = "",
    now: datetime | None = None,
) -> Market:
    """The whole page: rails, in the order they are rendered.

    ⚠️ WITHOUT COORDINATES NOTHING IS A RECOMMENDATION. A visitor who declined
    the permission gets one city-wide browse rail, `is_recommendation=False`,
    because a recommendation this product cannot place within the radius is not
    a recommendation it is allowed to make. They still get a page — a blank
    screen for the ~35% who tap Block is a worse answer than an honest browse.
    """
    listings = await _listings(db, lat=lat, lng=lng, now=now)
    # ⚠️ THE CANDIDATES' CLOCK, NOT THE SERVER'S. "Good for breakfast" is a
    # claim about where the diner is standing, and the kitchens around them are
    # the only evidence of that this surface has — it holds no profile and no
    # timezone of its own. Every candidate is in one city in practice, so the
    # first one's timezone is the city's; with no candidates at all there is no
    # page to label.
    window = meal_window(
        local_now(listings[0].restaurant.timezone).time()
        if listings
        else datetime.now(UTC).time()
    )
    size = settings.discovery_rail_size

    if lat is None or lng is None:
        return Market(
            rails=_city_rails(listings, seed, size),
            radius_km=settings.discovery_radius_km,
            browse_km=settings.discovery_browse_km,
            window=window,
            located=False,
        )

    within = [
        l for l in listings
        if l.distance_km is not None
        and l.distance_km <= settings.discovery_radius_km
    ]
    ranked = _tiered(within, seed)

    # How many rails each kitchen is already in, so the cap can be applied as
    # the rails are built rather than by rebuilding them afterwards.
    used: dict[int, int] = {}

    # Every kitchen already on the page, so a rail that would add nothing new
    # can be dropped rather than rendered as a second copy of the one above it.
    shown: set[int] = set()

    def take(rows: list[Listing], *, limit: int | None = None) -> tuple[Listing, ...]:
        picked = []
        for listing in rows:
            if used.get(listing.restaurant.id, 0) >= MAX_RAILS_PER_KITCHEN:
                continue
            picked.append(listing)
            if len(picked) >= (limit or size):
                break

        # ⚠️ A RAIL THAT SURFACES NOTHING NEW IS NOISE, and in a thin
        # neighbourhood it is the common case: with two kitchens in range,
        # "Near you" and "New on NOKVO" and "Under ₹200" are the same two cards
        # three times over, which reads as a bug rather than as a small
        # neighbourhood. A rail exists to show a diner something they have not
        # already scrolled past.
        if picked and all(l.restaurant.id in shown for l in picked):
            return ()

        for listing in picked:
            used[listing.restaurant.id] = used.get(listing.restaurant.id, 0) + 1
            shown.add(listing.restaurant.id)
        return tuple(picked)

    radius = f"{settings.discovery_radius_km:g}"
    rails: list[Rail] = []

    # The spine. Built BEFORE the cap has anything in it, so the nearest open
    # kitchens are never crowded out of the one rail everybody reads.
    spine = take([l for l in ranked if l.open_now is not False])
    if spine:
        rails.append(
            Rail(
                key="near",
                title="Near you",
                why=_disclose((
                    f"Open now and within {radius} km of you. Kitchens the same "
                    "distance away are shown in a different order to every "
                    "diner, so each one gets a turn at the top."
                ), spine),
                is_recommendation=True,
                listings=spine,
            )
        )

    # ⚠️ BUILT BEFORE THE GENERIC RAILS, AND THE ORDER IS THE PROMISE. The cap
    # below lets a kitchen hold two rails; a new kitchen that is also near and
    # also cheap would spend both on rails it did not need, and the one rail
    # that exists to make it findable at all would come up empty. The bounded
    # lift is only a lift if it is claimed first.
    fresh = take([l for l in ranked if l.is_new])
    if fresh:
        rails.append(
            Rail(
                key="new",
                title="New on NOKVO",
                why=_disclose((
                    f"Joined in the last {settings.discovery_new_days} days and "
                    f"within {radius} km. A new kitchen gets a guaranteed place "
                    "here for its first weeks so it is findable at all — the "
                    "lift expires, it is not permanent."
                ), fresh),
                is_recommendation=True,
                listings=fresh,
            )
        )

    now_rail = take([l for l in ranked if _in_window(l, window)])
    if now_rail:
        rails.append(
            Rail(
                key="window",
                title=f"Good for {window}",
                why=_disclose((
                    f"It is {window} where these kitchens are, and each of them "
                    "serves it — by their own menu sections, not our guess. "
                    "Order is rotated per visitor."
                ), now_rail),
                is_recommendation=True,
                listings=now_rail,
            )
        )

    cheap = take([l for l in ranked if _budget(l)])
    if cheap:
        rails.append(
            Rail(
                key="budget",
                title="Under ₹200",
                why=_disclose((
                    "Something on the menu costs ₹200 or less, and they are "
                    f"within {radius} km."
                ), cheap),
                is_recommendation=True,
                listings=cheap,
            )
        )

    veg = take([l for l in ranked if l.veg_only])
    if veg:
        rails.append(
            Rail(
                key="veg",
                title="Pure veg",
                why=_disclose((
                    "Every available dish on their menu is vegetarian, and they "
                    f"are within {radius} km."
                ), veg),
                is_recommendation=True,
                listings=veg,
            )
        )

    rails.extend(_browse_rails(listings, seed, size))
    return Market(
        rails=tuple(rails),
        radius_km=settings.discovery_radius_km,
        browse_km=settings.discovery_browse_km,
        window=window,
        located=True,
    )


def _browse_rails(listings: list[Listing], seed: str, size: int) -> list[Rail]:
    """The bands beyond the radius.

    ⚠️ BROWSE, NEVER A PICK. `is_recommendation=False` on both, and the titles
    say the distance out loud. The radius rule is a promise about what this
    product RECOMMENDS; showing a diner what else exists, plainly labelled, does
    not break it, and hiding the rest of the city from somebody in a thin
    neighbourhood does not serve them.
    """
    radius = settings.discovery_radius_km
    browse = settings.discovery_browse_km

    near_ish = _tiered(
        [
            l for l in listings
            if l.distance_km is not None and radius < l.distance_km <= browse
        ],
        seed,
    )
    far = _tiered(
        [
            l for l in listings
            if l.distance_km is not None and l.distance_km > browse
        ],
        seed,
    )

    # ⚠️ THE SLICES ARE TAKEN FIRST, SO THE DISCLOSURE DESCRIBES WHAT IS
    # ACTUALLY SHOWN. Asking whether a promoted kitchen exists in `near_ish`
    # rather than in the visible `near_ish[:size]` would print the note on a
    # rail whose promoted entry was cut off — a disclosure about something the
    # diner cannot see is noise, and noise is how a real one gets ignored.
    rails = []
    if near_ish:
        shown = tuple(near_ish[:size])
        rails.append(
            Rail(
                key="further",
                title=f"A bit further · {radius:g}–{browse:g} km",
                why=_disclose(
                    "Outside the distance we will recommend, so these are here "
                    "to browse rather than as picks.",
                    shown,
                ),
                is_recommendation=False,
                listings=shown,
            )
        )
    if far:
        shown = tuple(far[:size])
        rails.append(
            Rail(
                key="far",
                title=f"Further afield · over {browse:g} km",
                # ⚠️ "Not a ranking" WAS TRUE AND IS NOT ANY MORE when a paid
                # kitchen is in the band — priority reorders within a band, and
                # these bands are bands. Saying "not a ranking" over a list that
                # money reordered is exactly the claim §64's disclosure exists
                # to stop, so the sentence goes and `_disclose` says what is
                # actually happening.
                why=_disclose(
                    "Everything else on NOKVO near this city, in no particular "
                    "order.",
                    shown,
                ),
                is_recommendation=False,
                listings=shown,
            )
        )
    return rails


def _city_rails(listings: list[Listing], seed: str, size: int) -> tuple[Rail, ...]:
    """The page for a visitor who gave no location.

    One rail, city-wide, and it is NOT a recommendation. Bucketed popularity
    tiers it and the rotation orders it; there is no distance to rank on and
    none is invented.
    """
    if not listings:
        return ()

    ordered = sorted(
        listings,
        key=lambda l: (
            0 if l.open_now is not False else 1,
            l.penalty,
            -l.popularity,  # the BUCKET, not a count
            _rotation_key(seed, l.restaurant.id),
        ),
    )
    return (
        Rail(
            key="city",
            title="Around the city",
            why=(
                "You have not shared your location, so these are not sorted by "
                "distance and none of them is a recommendation — turn on "
                "location to see what is actually near you. Order is rotated "
                "per visitor, and popularity is grouped into broad bands rather "
                "than ranked, so the busiest kitchen does not simply stay on "
                "top."
            ),
            is_recommendation=False,
            listings=tuple(ordered[:size]),
        ),
    )
