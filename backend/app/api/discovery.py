"""`GET /api/discovery/*` — the public listing surface behind the search box.

WHY THIS IS PUBLIC, when nothing else here is.

The two auth patterns already in this codebase both fail for a typeahead. A
session cookie (`/api/chat`, the console) assumes the caller has signed in, and
the diner using the search box is a stranger who has not — behind a session the
box returns nothing to exactly the person it exists for. A shared secret
(`/api/diner/*`, `DINER_API_KEY`) works only because `agent.py` is a server;
this runs as JavaScript on a diner's phone, where any key ships to the browser
and is a speed bump, not a secret.

So: public, and the payload is chosen to make that safe rather than merely
tolerable. Everything returned here is what a restaurant already publishes to
be found by — name, cuisine, area, dish names, prices. No diner data, no order
data, no cart, nothing tenant-private. The `menu` router keeps owning the
authenticated, editable view of the same rows; this one is read-only and
returns a strict subset.

What public does cost is scraping and hammering, and neither is answered by
authentication anyway — a key in the browser would be read out and used. The
brakes here are structural: a minimum query length, hard result caps, and
substring matching that is never open-ended. Rate limiting belongs at the
ingress and is not built yet.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo import distance_km
from app.core.config import settings
from app.core.db import get_session
from app.core.ratelimit import SlidingWindow, limiter
from app.support import service as support
from app.core.similarity import fold, similar
from app.discovery import market
from app.discovery.query import Craving, parse
from app.models.menu import MenuCategory, MenuItem
from app.models.menu_option import MenuOption, MenuOptionGroup
from app.models.restaurant import Restaurant
from app.orders.admission import is_open_at, local_now

log = logging.getLogger("nokvo.api.discovery")

router = APIRouter(prefix="/api/discovery", tags=["discovery"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

# Below this, a substring match is everything and nothing. Two characters is
# also what keeps a one-key typo from scanning every menu row in the database.
MIN_QUERY = 2
# Rows pulled from the database before ranking. A ceiling, not a page size:
# ranking happens in Python, so this bounds the work regardless of how common
# the term is.
SCAN_CAP = 60
# A type-ahead legitimately fires often — debounced to one request per ~180ms
# of typing, so a fast diner can honestly make a dozen in a minute. Sixty
# leaves that untouched and still stops a scraper walking the alphabet.
_LIMIT = SlidingWindow(limit=settings.search_rate_per_minute, window=60.0)

# A type-ahead that takes longer than this has already missed its moment — the
# diner has typed two more characters and a newer request is on its way. The
# engine now carries its own connect timeout, so this is the second line rather
# than the first, and it bounds every cause rather than one of them.
QUERY_BUDGET_SECONDS = 3.0

# Rows pulled for the fuzzy fallback, which runs only when exact matching found
# nothing. `pg_trgm` with a GIN index is the real answer to spelling variance
# and is what this should become — but it is Postgres-only, and the offline
# suite runs on SQLite, so scoring a bounded scan in Python is what works on
# both. At twelve restaurants that scan is trivial; it is not a plan for
# twelve thousand.
FUZZY_SCAN = 400


class RestaurantHit(BaseModel):
    slug: str
    name: str
    cuisine: str | None
    area: str | None
    # Kilometres, one decimal — and absent whenever either side lacks
    # coordinates. `Restaurant.latitude` is nullable on purpose and the model
    # says why: a restaurant without coordinates is ranked by other signals and
    # never described as near or far. A number invented here would read to a
    # diner as measured.
    distance_km: float | None
    # E.164 digits, ready for `wa.me/<number>`. Null means discovery cannot
    # hand this diner off to that kitchen's own WhatsApp yet.
    whatsapp_phone: str | None
    # Seeded demo listing. Surfaced rather than filtered because every seeded
    # restaurant is one today, so excluding them returns an empty search — but
    # a demo listing presented as a real business is a restaurant that cannot
    # fill the order, so the caller MUST mark it.
    is_demo: bool


class DishHit(BaseModel):
    id: int
    name: str
    description: str | None
    price_paise: int
    veg: bool
    spice: str | None
    restaurant_slug: str
    restaurant_name: str
    # The kitchen's own WhatsApp, carried on the DISH as well as the
    # restaurant. Discovery's whole purpose is to hand a diner off to the
    # restaurant that can cook the thing they just found, and a diner who
    # searched "biryani" picked a dish, not a venue — without this the most
    # common result in the list is the one that cannot complete the journey.
    #
    # Not a privacy widening: it is the same public business number already on
    # `RestaurantHit`, reached by a different row.
    restaurant_whatsapp_phone: str | None
    is_demo: bool


class SearchResults(BaseModel):
    query: str
    restaurants: list[RestaurantHit]
    dishes: list[DishHit]


def _fuzzy_hit(query_tokens: list[str], candidate: str) -> bool:
    """Does every word the diner typed find a near-match in `candidate`?

    The completeness rule is borrowed from the cart resolver and matters for
    the same reason: matching on ANY word overlap silently turns "mutton
    biryani" into Chicken Biryani. Requiring all of them keeps a misspelling
    findable without making a different dish findable.

    `max_length_gap=1` is the second half of that, and it was added because
    live data broke the first half. Searching "biriyani" returned **Osmania
    Bake House**, whose cuisine is "Irani": `biryani`/`irani` scores 0.833,
    above a threshold measured on dish words where no such pair existed. No
    ratio separates that from jamun/jamoon at 0.727 — length does. See
    `app/core/similarity.similar`.
    """
    words = fold(candidate).split()
    if not words:
        return False
    return all(
        any(similar(token, word, max_length_gap=1) for word in words)
        for token in query_tokens
    )


def _contains(term: str) -> str:
    """A LIKE pattern that matches `term` literally.

    `%` and `_` are wildcards, so a diner typing "50% off" or "chicken_65"
    would otherwise widen their own query into a table scan that matches
    nearly everything. Escaped here, with `escape="\\\\"` at every call site.
    """
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


#: Great-circle distance, or None when either point is unknown.
#:
#: MOVED TO `app/core/geo.py` on 2026-08-29, when delivery started needing the
#: same number to decide whether an address is inside a restaurant's radius. Two
#: haversines in one codebase agree until somebody tunes one of them. The alias
#: stays so this module's call sites read as they always did.
_distance_km = distance_km


@router.get(
    "/search",
    response_model=SearchResults,
    dependencies=[Depends(limiter(_LIMIT, "searches"))],
)
async def search(
    db: SessionDep,
    q: Annotated[str, Query(max_length=80)] = "",
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
) -> SearchResults:
    """Restaurants and dishes matching `q`, for the discovery search box.

    A short or blank query returns empty lists rather than a 422: the caller
    fires this on every keystroke, and an error is not a useful answer to "the
    diner has typed one letter so far".
    """
    term = q.strip()
    if len(term) < MIN_QUERY:
        return SearchResults(query=term, restaurants=[], dishes=[])

    try:
        return await asyncio.wait_for(
            _search(db, term, lat, lng, limit), timeout=QUERY_BUDGET_SECONDS
        )
    except (TimeoutError, SQLAlchemyError) as exc:
        # EMPTY, not an error. Search is an enhancement — the diner can always
        # just ask the question, which is the actual feature — and an error
        # under the composer would make a working surface look broken.
        #
        # The cost of that choice, stated plainly: "the database is unreachable"
        # renders identically to "nothing matched". That is tolerable HERE
        # because the surface degrades to "no suggestions" rather than to "no
        # restaurants exist", and a diner reads an empty dropdown as "keep
        # typing". It would not be tolerable on anything they act on.
        log.warning("discovery search failed for %r: %s", term, exc)
        return SearchResults(query=term, restaurants=[], dishes=[])


async def _search(
    db: AsyncSession,
    term: str,
    lat: float | None,
    lng: float | None,
    limit: int,
) -> SearchResults:
    """The queries themselves, split out so the handler above can bound them.

    Separate because `asyncio.wait_for` needs something to wrap, and because it
    keeps the failure policy — what a diner sees when this cannot run — in one
    readable place rather than threaded through the query code.
    """
    pattern = _contains(term)
    lowered = term.lower()
    tokens = [t for t in fold(term).split() if t]

    restaurant_rows = (
        (
            await db.execute(
                select(Restaurant)
                .where(
                    or_(
                        Restaurant.name.ilike(pattern, escape="\\"),
                        Restaurant.cuisine.ilike(pattern, escape="\\"),
                        Restaurant.delivery_area.ilike(pattern, escape="\\"),
                        # The words the kitchen chose for itself. Cast to text
                        # and matched as one blob, the same way `MenuItem.tags`
                        # is below — a JSON array has no `ilike`, and the
                        # alternative is a join per term for no better answer.
                        cast(Restaurant.tags, String).ilike(pattern, escape="\\"),
                    )
                )
                .limit(SCAN_CAP)
            )
        )
        .scalars()
        .all()
    )

    restaurants = [
        RestaurantHit(
            slug=r.slug,
            name=r.name,
            cuisine=r.cuisine,
            area=r.delivery_area,
            distance_km=_distance_km(lat, lng, r.latitude, r.longitude),
            whatsapp_phone=r.whatsapp_phone,
            is_demo=r.is_demo,
        )
        for r in restaurant_rows
    ]
    # SPELLING. `biryani` matched three dishes and `biriyani` matched none —
    # one letter, and README §25 already records that for Indic-language diners
    # this variance is the norm rather than an edge case. Substring matching
    # cannot see past it, so when it finds nothing the same similarity rule the
    # cart resolver uses gets a turn.
    #
    # Only as a FALLBACK: exact substring is faster, more precise, and right
    # nearly always. This costs a scan on the queries that would otherwise have
    # returned an empty dropdown.
    fuzzy_rows: list[Restaurant] = []
    if not restaurants and tokens:
        rows = (
            (await db.execute(select(Restaurant).limit(FUZZY_SCAN)))
            .scalars()
            .all()
        )
        fuzzy_rows = list(rows)
        restaurants = [
            RestaurantHit(
                slug=r.slug,
                name=r.name,
                cuisine=r.cuisine,
                area=r.delivery_area,
                distance_km=_distance_km(lat, lng, r.latitude, r.longitude),
                whatsapp_phone=r.whatsapp_phone,
                is_demo=r.is_demo,
            )
            for r in rows
            if _fuzzy_hit(
                tokens, f"{r.name} {r.cuisine or ''} {' '.join(r.tags or [])}"
            )
        ]

    # ⚠️ THE FIRST REPUTATION SIGNAL IN THIS SORT, and it is deliberately
    # narrow. Ranking was prefix match, then distance, then alphabet — three
    # facts, none of them a judgement. This adds one: a restaurant sitting on
    # support tickets nobody has answered ranks below an equivalent kitchen
    # that has.
    #
    # It is BOUNDED at 2 and never hides anybody, it is REVERSIBLE the moment a
    # ticket is answered because it is computed from live rows rather than a
    # stored score, and it sits BELOW the prefix match — somebody who typed a
    # restaurant's name still gets that restaurant first. Being behind on
    # support should cost a kitchen discovery, not the diners who already know
    # who they are looking for.
    #
    # One grouped query over the candidate set, not a lookup per restaurant.
    # This is the busiest read path in the product and the only one with no
    # login in front of it.
    by_slug = {r.slug: r.id for r in restaurant_rows}
    by_slug.update({r.slug: r.id for r in fuzzy_rows})
    penalties = await support.penalties_for(
        db, [by_slug[r.slug] for r in restaurants if r.slug in by_slug]
    )

    # Rank: what the diner literally started typing first, then support
    # standing, then what is closest, then alphabetically. Unknown distance
    # sorts last rather than being treated as zero — "we don't know" must never
    # outrank "2 km away".
    restaurants.sort(
        key=lambda r: (
            0 if r.name.lower().startswith(lowered) else 1,
            penalties.get(by_slug.get(r.slug, -1), 0),
            r.distance_km if r.distance_km is not None else float("inf"),
            r.name.lower(),
        )
    )

    dish_rows = (
        await db.execute(
            select(MenuItem, Restaurant)
            .join(Restaurant, MenuItem.restaurant_id == Restaurant.id)
            .where(
                MenuItem.available.is_(True),
                or_(
                    MenuItem.name.ilike(pattern, escape="\\"),
                    MenuItem.description.ilike(pattern, escape="\\"),
                    # Tags are a JSON array — JSONB on Postgres, JSON on the
                    # SQLite the offline suite runs against — and there is no
                    # containment operator common to both. Casting to text and
                    # matching the serialised array is portable and good enough
                    # for a typeahead; it is a substring match, not real
                    # containment, so "veg" also matches "non-veg" here. Worth
                    # replacing with a real index if tag search ever carries
                    # weight beyond suggesting.
                    cast(MenuItem.tags, String).ilike(pattern, escape="\\"),
                ),
            )
            .limit(SCAN_CAP)
        )
    ).all()

    dishes = [
        DishHit(
            id=item.id,
            name=item.name,
            description=item.description,
            price_paise=item.price_paise,
            veg=item.veg,
            spice=item.spice,
            restaurant_slug=restaurant.slug,
            restaurant_name=restaurant.name,
            restaurant_whatsapp_phone=restaurant.whatsapp_phone,
            is_demo=restaurant.is_demo,
        )
        for item, restaurant in dish_rows
    ]
    if not dishes and tokens:
        rows = (
            await db.execute(
                select(MenuItem, Restaurant)
                .join(Restaurant, MenuItem.restaurant_id == Restaurant.id)
                .where(MenuItem.available.is_(True))
                .limit(FUZZY_SCAN)
            )
        ).all()
        dishes = [
            DishHit(
                id=item.id,
                name=item.name,
                description=item.description,
                price_paise=item.price_paise,
                veg=item.veg,
                spice=item.spice,
                restaurant_slug=restaurant.slug,
                restaurant_name=restaurant.name,
                restaurant_whatsapp_phone=restaurant.whatsapp_phone,
                is_demo=restaurant.is_demo,
            )
            for item, restaurant in rows
            if _fuzzy_hit(tokens, item.name)
        ]

    dishes.sort(
        key=lambda d: (
            0 if d.name.lower().startswith(lowered) else 1,
            d.name.lower(),
        )
    )

    return SearchResults(
        query=term,
        restaurants=restaurants[:limit],
        dishes=dishes[:limit],
    )


# ============================================================================
# PLACES — the same data, grouped the way a diner reads it.
#
# `/search` above answers a type-ahead: two flat lists, because the diner is
# picking one row out of a dropdown. The chat surface asks a different
# question. "Best biryani near me" is answered by KITCHENS, each carrying the
# dishes that actually matched — a dish with no kitchen under it cannot be
# ordered, and a kitchen with no dish under it does not explain why it is on
# the screen.
#
# Same brakes as `/search`, deliberately: the same escaping, the same scan
# caps, the same 3-second budget, and the same fail-to-empty policy. This is a
# second shape over the same public data, not a second security posture.
# ============================================================================

# Four kitchens is what fits on a phone before the answer above them scrolls
# away, and a diner choosing where to eat is not helped by a fifth.
PLACE_LIMIT = 4
# Enough to show why this kitchen matched, not its whole menu. `dish_count`
# carries the true total, and the card's expand control fetches the rest.
DISHES_PER_PLACE = 3

# Candidate dishes pulled before grouping — deliberately far above `SCAN_CAP`,
# which `/search` uses.
#
# The two endpoints face different query shapes. A type-ahead always has a
# substring, so its candidate set is small and sixty is generous. A craving
# does not: "vegetarian dinner for two" carries no keyword at all and matches
# roughly half the database, so sixty rows is an arbitrary slice of it.
#
# Observed live, and it is why this number exists at all: that exact query
# returned Deccan Dum House with two of its three vegetarian dishes and NO
# expand control — `dish_count` had been truncated along with the rows, so the
# card believed it was already showing everything and offered no way to the
# third. A cap that silently edits the truth is worse than a slower query.
#
# Still a bounded scan, and still not a plan for twelve thousand restaurants —
# the same caveat `FUZZY_SCAN` carries. Real filtering belongs in the index.
PLACE_SCAN = 240

# Ordered, so "spicy" can mean "at least medium" and "mild" can mean "at most
# mild". A NULL level is excluded by BOTH — `spice` is nullable, and a dish
# nobody has graded must not be promised as hot or as gentle.
_SPICE_ORDER = ("none", "mild", "medium", "hot")
_SPICE_FILTERS = {
    "hot": ("medium", "hot"),
    "mild": ("none", "mild"),
}

# "Within 6 km of Tolichowki, Hyderabad" -> "Tolichowki". `delivery_area` is a
# sentence a diner reads; a card needs the token out of it.
_LOCALITY = re.compile(r"\bof\s+(.+)$", re.IGNORECASE)


class PlaceDish(BaseModel):
    id: int
    name: str
    description: str | None
    price_paise: int
    veg: bool
    spice: str | None
    popular: bool
    # Nullable everywhere today — no seeded fixture has a photo — so a card
    # MUST be designed to look finished without one. Carried because the column
    # exists and the console can fill it.
    image_url: str | None
    tags: list[str]


class Place(BaseModel):
    """A kitchen, with the dishes that matched, as a card renders it."""

    slug: str
    name: str
    cuisine: str | None
    # The full sentence, kept because it is the honest answer to "do you
    # deliver to me", and the locality parsed out of it because that is what
    # fits on one line of a card.
    area: str | None
    locality: str | None
    distance_km: float | None
    whatsapp_phone: str | None
    is_demo: bool

    hours: str | None
    # "HH:MM", for a card that wants to say "Opens 11:30" rather than "Closed".
    opens_at: str | None
    prep_time_minutes: int
    # None when the kitchen has not configured hours. NOT False: "we don't
    # know" and "it is shut" are different sentences, and only one of them
    # should stop a diner messaging them.
    open_now: bool | None
    accepts_orders: bool

    dishes: list[PlaceDish]
    # Every dish that matched, not just the ones carried above.
    dish_count: int
    matched_on: Literal["dish", "name", "cuisine", "area"]


class PlaceResults(BaseModel):
    query: str
    places: list[Place]


class PlaceMenu(BaseModel):
    """One kitchen's full public menu — what "+N more" expands into."""

    slug: str
    name: str
    dishes: list[PlaceDish]


def _locality(area: str | None) -> str | None:
    if not area:
        return None
    match = _LOCALITY.search(area.strip())
    token = match.group(1) if match else area
    # "Tolichowki, Hyderabad" -> "Tolichowki". The city is the same for every
    # row here and spends a card's width saying nothing.
    return token.split(",")[0].strip() or None


def _dish(item: MenuItem) -> PlaceDish:
    return PlaceDish(
        id=item.id,
        name=item.name,
        description=item.description,
        price_paise=item.price_paise,
        veg=item.veg,
        spice=item.spice,
        popular=item.popular,
        image_url=item.image_url,
        tags=list(item.tags or []),
    )


def _dish_filters(craving: Craving) -> list:
    """The craving's constraints, as SQL.

    Applied in the QUERY rather than to the rows it returns, because `SCAN_CAP`
    truncates before Python ever sees them: filtering afterwards would silently
    return "no vegetarian dishes" whenever the first sixty matches happened to
    be meat.
    """
    clauses = [MenuItem.available.is_(True)]
    if craving.veg is not None:
        clauses.append(MenuItem.veg.is_(craving.veg))
    if craving.max_price_paise is not None:
        clauses.append(MenuItem.price_paise <= craving.max_price_paise)
    if craving.spice in _SPICE_FILTERS:
        clauses.append(MenuItem.spice.in_(_SPICE_FILTERS[craving.spice]))
    return clauses


def _term_clause(term: str, columns) -> object:
    pattern = _contains(term)
    return or_(*[column.ilike(pattern, escape="\\") for column in columns])


def _open_now(restaurant: Restaurant) -> bool | None:
    if restaurant.opens_at is None or restaurant.closes_at is None:
        return None
    local = local_now(restaurant.timezone)
    return is_open_at(local.time(), restaurant.opens_at, restaurant.closes_at)


async def find_places(
    db: AsyncSession,
    craving: Craving,
    lat: float | None = None,
    lng: float | None = None,
    limit: int = PLACE_LIMIT,
) -> list[Place]:
    """Kitchens matching a craving, each carrying the dishes that matched.

    Bounded and fail-open for the same reason `/search` is: this runs on a
    surface where a slow or broken database must degrade to "no cards", never
    to a broken answer. The chat handler relies on that — a discovery outage
    must not cost the diner their reply.
    """
    if craving.is_empty():
        return []
    try:
        return await asyncio.wait_for(
            _find_places(db, craving, lat, lng, limit),
            timeout=QUERY_BUDGET_SECONDS,
        )
    except (TimeoutError, SQLAlchemyError) as exc:
        log.warning("place search failed for %r: %s", craving.terms, exc)
        return []


async def _find_places(
    db: AsyncSession,
    craving: Craving,
    lat: float | None,
    lng: float | None,
    limit: int,
) -> list[Place]:
    """One joined query, then grouping.

    EVERY term must be satisfied — and this is the decision that matters most
    in this function. Matching on ANY word overlap is precisely how "mutton
    biriyani" becomes Chicken Biryani, which README §29 records as the failure
    the cart resolver's completeness rule was borrowed to prevent, and which
    `tests/discovery/test_search.py` pins for `/search`. An OR here returns
    every biryani in the city to a diner who asked for prawn biryani, and it
    looks like a working search while doing it.

    A term may be satisfied by the DISH or by its KITCHEN, which is the second
    half of the rule. "Hyderabadi biryani" is one craving spanning two tables:
    no dish is called "hyderabadi" and no restaurant is called "biryani", so
    requiring both terms of one column finds nothing a diner would accept.
    """
    dish_columns = (MenuItem.name, MenuItem.description, cast(MenuItem.tags, String))
    place_columns = (
        Restaurant.name,
        Restaurant.cuisine,
        Restaurant.delivery_area,
        cast(Restaurant.tags, String),
    )

    where = _dish_filters(craving)
    where += [
        _term_clause(term, (*dish_columns, *place_columns))
        for term in craving.terms
    ]

    rows = (
        await db.execute(
            select(MenuItem, Restaurant)
            .join(Restaurant, MenuItem.restaurant_id == Restaurant.id)
            .where(*where)
            # A craving of pure constraints — "vegetarian dinner for two", the
            # commonest shape of the openers this surface offers — reaches
            # here with no term at all, so the ordering has to be the one a
            # diner would pick by if `PLACE_SCAN` ever bites.
            .order_by(MenuItem.popular.desc(), MenuItem.price_paise.asc())
            .limit(PLACE_SCAN)
        )
    ).all()

    # SPELLING, exactly as `/search` handles it and for the same reason: only
    # as a fallback, and only when the diner gave words to misspell.
    #
    # `_fuzzy_hit` already applies the same completeness rule across the tokens
    # it is handed, so the whole craving goes in at once rather than a term at
    # a time. The `max_length_gap=1` guard inside it is what keeps `biriyani`
    # off a kitchen whose cuisine is "Irani" — see README §29.
    if not rows and craving.terms:
        scanned = (
            await db.execute(
                select(MenuItem, Restaurant)
                .join(Restaurant, MenuItem.restaurant_id == Restaurant.id)
                .where(*_dish_filters(craving))
                .limit(FUZZY_SCAN)
            )
        ).all()
        terms = list(craving.terms)
        rows = [
            (item, restaurant)
            for item, restaurant in scanned
            if _fuzzy_hit(terms, _haystack(item, restaurant))
        ]

    kitchens: dict[int, Restaurant] = {}
    matches: dict[int, list[MenuItem]] = {}
    for item, restaurant in rows:
        kitchens[restaurant.id] = restaurant
        matches.setdefault(restaurant.id, []).append(item)

    places = [
        _place(
            kitchens[rid],
            dishes,
            _matched_on(kitchens[rid], dishes, craving.terms),
            _distance_km(
                lat, lng, kitchens[rid].latitude, kitchens[rid].longitude
            ),
        )
        for rid, dishes in matches.items()
    ]

    # ⚠️ THE RADIUS BINDS THE BOT TOO, and this is the line that makes that
    # true. Every kitchen the model names is a recommendation — it appears as a
    # card, under prose saying which one to pick — so a bot recommending
    # somewhere 9 km away while the marketplace beneath it caps at 3 would make
    # the cap a decoration. Applied only when coordinates exist: without them
    # there is no distance to test, and refusing everything would be worse than
    # answering without one. See README §64.
    if lat is not None and lng is not None:
        places = [
            p for p in places
            if p.distance_km is not None
            and p.distance_km <= settings.discovery_radius_km
        ]

    places.sort(
        key=lambda p: (
            # What the diner asked for beats what merely shares a word with it.
            0 if p.matched_on == "dish" else 1,
            # Unknown distance sorts LAST, never as zero — "we don't know"
            # must not outrank "2 km away". Same rule as `/search`.
            market._band(p.distance_km),
            0 if any(d.popular for d in p.dishes) else 1,
            # ⚠️ THE ALPHABET USED TO BE HERE, and it was not neutral: it made
            # "Amma's Tiffin Room" outrank "Wrap District" on every tie, for
            # every diner, forever. A rotation keyed off the craving spreads
            # that top slot across kitchens that are genuinely tied, and is
            # stable for one search so cards do not shuffle under a thumb.
            market._rotation_key(" ".join(craving.terms), p.slug),
        )
    )
    return places[:limit]


def _haystack(item: MenuItem, restaurant: Restaurant) -> str:
    """Everything one term is allowed to match, as one string."""
    return " ".join(
        filter(
            None,
            (
                item.name,
                item.description,
                " ".join(item.tags or []),
                restaurant.name,
                restaurant.cuisine,
                restaurant.delivery_area,
            ),
        )
    )


def _matched_on(
    restaurant: Restaurant, dishes: list[MenuItem], terms: tuple[str, ...]
) -> str:
    """Did the food match, or only the kitchen it is served in?

    This drives the ranking — a diner who typed a dish wants the kitchen that
    cooks it ahead of one that merely shares a word with it — and it drives
    what the card says about itself. A kitchen reached through its cuisine is
    a suggestion; a kitchen reached through a dish is an answer.
    """
    if not terms:
        return "dish"
    tokens = list(terms)
    for item in dishes:
        food = fold(
            " ".join(filter(None, (item.name, item.description, " ".join(item.tags or []))))
        )
        # Substring first, then the same similarity rule the fuzzy fallback
        # used to find this row in the first place. Without the second test a
        # misspelt dish is reported as a NAME match — "mutton biriyani" reaches
        # Mutton Dum Biryani through the fallback, and would then be ranked and
        # described as though the diner had merely typed the restaurant.
        if all(term in food for term in tokens) or _fuzzy_hit(tokens, food):
            return "dish"
    return _identity_field(restaurant, terms)


def _identity_field(
    restaurant: Restaurant, terms: tuple[str, ...]
) -> Literal["name", "cuisine", "area"]:
    """Which part of the kitchen the diner's words actually hit.

    TAGS ANSWER "cuisine", deliberately, rather than widening the return type.
    A tag is the kitchen describing what it cooks, which is the same claim
    `cuisine` makes with fewer words — and to a diner reading "matched on
    cuisine" the sentence is true either way. Adding a fourth value would mean
    touching every consumer of `matched_on` to teach them a distinction the
    diner cannot see.

    Tags are checked LAST so a real `cuisine` still wins the attribution: if
    both hit, the column the restaurant filled in deliberately is the better
    answer.
    """
    for field, value in (
        ("name", restaurant.name),
        ("cuisine", restaurant.cuisine),
        ("area", restaurant.delivery_area),
        ("cuisine", " ".join(restaurant.tags or [])),
    ):
        folded = fold(value or "")
        if any(term in folded for term in terms):
            return field  # type: ignore[return-value]
    return "name"


def _place(
    restaurant: Restaurant,
    dishes: list[MenuItem],
    matched_on: str,
    distance_km: float | None,
) -> Place:
    ordered = sorted(
        dishes, key=lambda d: (0 if d.popular else 1, d.price_paise, d.name.lower())
    )
    return Place(
        slug=restaurant.slug,
        name=restaurant.name,
        cuisine=restaurant.cuisine,
        area=restaurant.delivery_area,
        locality=_locality(restaurant.delivery_area),
        distance_km=distance_km,
        whatsapp_phone=restaurant.whatsapp_phone,
        is_demo=restaurant.is_demo,
        hours=restaurant.hours,
        opens_at=restaurant.opens_at.strftime("%H:%M") if restaurant.opens_at else None,
        prep_time_minutes=restaurant.prep_time_minutes,
        open_now=_open_now(restaurant),
        accepts_orders=restaurant.accepts_orders,
        dishes=[_dish(item) for item in ordered[:DISHES_PER_PLACE]],
        dish_count=len(ordered),
        matched_on=matched_on,  # type: ignore[arg-type]
    )


@router.get(
    "/places",
    response_model=PlaceResults,
    dependencies=[Depends(limiter(_LIMIT, "searches"))],
)
async def places(
    db: SessionDep,
    q: Annotated[str, Query(max_length=200)] = "",
    veg: Annotated[bool | None, Query()] = None,
    max_price_paise: Annotated[int | None, Query(ge=0, le=10_000_000)] = None,
    spice: Annotated[str | None, Query(max_length=16)] = None,
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
    limit: Annotated[int, Query(ge=1, le=10)] = PLACE_LIMIT,
) -> PlaceResults:
    """Kitchens for a craving, grouped with the dishes that matched.

    `q` is parsed as a SENTENCE, so this answers a raw "best biryani near me"
    as well as the extracted terms the chat surface already holds. Explicit
    filter parameters override whatever the parse found — that is what lets the
    client re-run the exact card set it is already showing, with coordinates
    attached, and get the same kitchens back in the same order plus distances.
    """
    craving = parse(q)
    craving = Craving(
        terms=craving.terms,
        veg=craving.veg if veg is None else veg,
        max_price_paise=(
            craving.max_price_paise if max_price_paise is None else max_price_paise
        ),
        spice=craving.spice if spice not in _SPICE_ORDER else spice,
    )
    return PlaceResults(
        query=" ".join(craving.terms),
        places=await find_places(db, craving, lat, lng, limit),
    )


@router.get(
    "/places/{slug}",
    response_model=PlaceMenu,
    dependencies=[Depends(limiter(_LIMIT, "searches"))],
)
async def place_menu(db: SessionDep, slug: str) -> PlaceMenu:
    """One kitchen's full public menu — what a card's "+N more" expands into.

    Only `available` items, and only the same public fields a card already
    shows. This is a wider view of the SAME data, not a wider payload: nothing
    here is a field `/places` would have refused to return.
    """
    restaurant = (
        await db.execute(select(Restaurant).where(Restaurant.slug == slug))
    ).scalar_one_or_none()
    if restaurant is None:
        raise HTTPException(status_code=404, detail="No such restaurant.")

    items = (
        (
            await db.execute(
                select(MenuItem)
                .where(
                    MenuItem.restaurant_id == restaurant.id,
                    MenuItem.available.is_(True),
                )
                .order_by(MenuItem.popular.desc(), MenuItem.sort_order.asc())
            )
        )
        .scalars()
        .all()
    )
    return PlaceMenu(
        slug=restaurant.slug,
        name=restaurant.name,
        dishes=[_dish(item) for item in items],
    )


class PublicMenuOption(BaseModel):
    name: str
    price_delta_paise: int
    available: bool


class PublicMenuOptionGroup(BaseModel):
    title: str
    min_select: int
    max_select: int
    options: list[PublicMenuOption]


class PublicMenuDish(PlaceDish):
    option_groups: list[PublicMenuOptionGroup]


class PublicMenuCategory(BaseModel):
    slug: str
    title: str
    dishes: list[PublicMenuDish]


class RestaurantProfile(BaseModel):
    """Explicit public fields for a kitchen's /dine page; never an ORM dump."""

    slug: str
    name: str
    cuisine: str | None
    locality: str | None
    area: str | None
    address: str | None
    city: str | None
    latitude: float | None
    longitude: float | None
    cover_image_url: str | None
    gallery_image_urls: list[str]
    tags: list[str]
    whatsapp_phone: str | None
    is_demo: bool
    hours: str | None
    opens_at: str | None
    closes_at: str | None
    timezone: str
    open_now: bool | None
    accepts_orders: bool
    prep_time_minutes: int
    categories: list[PublicMenuCategory]


async def _restaurant_profile(db: AsyncSession, slug: str) -> RestaurantProfile:
    restaurant = (
        await db.execute(select(Restaurant).where(Restaurant.slug == slug))
    ).scalar_one_or_none()
    if restaurant is None:
        raise HTTPException(status_code=404, detail="No such restaurant.")

    # Scope both sides of every join. A malformed category/option reference
    # must never put another restaurant's menu on this public page.
    rows = (
        await db.execute(
            select(MenuCategory, MenuItem)
            .join(MenuItem, MenuItem.category_id == MenuCategory.id)
            .where(
                MenuCategory.restaurant_id == restaurant.id,
                MenuItem.restaurant_id == restaurant.id,
                MenuItem.available.is_(True),
            )
            .order_by(MenuCategory.sort_order, MenuCategory.id, MenuItem.sort_order, MenuItem.id)
        )
    ).all()
    groups: dict[int, PublicMenuOptionGroup] = {}
    item_groups: dict[int, list[PublicMenuOptionGroup]] = {}
    if rows:
        option_rows = (
            await db.execute(
                select(MenuOptionGroup, MenuOption)
                .outerjoin(MenuOption, and_(
                    MenuOption.group_id == MenuOptionGroup.id,
                    MenuOption.restaurant_id == restaurant.id,
                ))
                .where(
                    MenuOptionGroup.restaurant_id == restaurant.id,
                    MenuOptionGroup.menu_item_id.in_([item.id for _, item in rows]),
                )
                .order_by(MenuOptionGroup.sort_order, MenuOptionGroup.id, MenuOption.sort_order, MenuOption.id)
            )
        ).all()
        for group, option in option_rows:
            if group.id not in groups:
                public_group = PublicMenuOptionGroup(
                    title=group.title, min_select=group.min_select,
                    max_select=group.max_select, options=[],
                )
                groups[group.id] = public_group
                item_groups.setdefault(group.menu_item_id, []).append(public_group)
            if option is not None:
                groups[group.id].options.append(PublicMenuOption(
                    name=option.name, price_delta_paise=option.price_delta_paise,
                    available=option.available,
                ))

    categories: dict[int, PublicMenuCategory] = {}
    for category, item in rows:
        if category.id not in categories:
            categories[category.id] = PublicMenuCategory(
                slug=category.slug, title=category.title, dishes=[],
            )
        categories[category.id].dishes.append(PublicMenuDish(
            **_dish(item).model_dump(), option_groups=item_groups.get(item.id, []),
        ))

    return RestaurantProfile(
        slug=restaurant.slug, name=restaurant.name, cuisine=restaurant.cuisine,
        locality=_locality(restaurant.delivery_area), area=restaurant.delivery_area,
        # The kitchen address, never its GST registration or owner's address.
        address=restaurant.pickup_address, city=restaurant.city,
        latitude=restaurant.latitude, longitude=restaurant.longitude,
        cover_image_url=restaurant.cover_image_url or next(
            (item.image_url for _, item in rows if item.image_url), None,
        ),
        gallery_image_urls=list(restaurant.gallery_image_urls or []),
        tags=list(restaurant.tags or []), whatsapp_phone=restaurant.whatsapp_phone,
        is_demo=restaurant.is_demo, hours=restaurant.hours,
        opens_at=restaurant.opens_at.strftime("%H:%M") if restaurant.opens_at else None,
        closes_at=restaurant.closes_at.strftime("%H:%M") if restaurant.closes_at else None,
        timezone=restaurant.timezone, open_now=_open_now(restaurant),
        accepts_orders=restaurant.accepts_orders,
        prep_time_minutes=restaurant.prep_time_minutes,
        categories=list(categories.values()),
    )


@router.get(
    "/restaurants/{slug}",
    response_model=RestaurantProfile,
    dependencies=[Depends(limiter(_LIMIT, "searches"))],
)
async def restaurant_profile(db: SessionDep, slug: str) -> RestaurantProfile:
    """Public restaurant identity, available menu and published option prices."""
    if len(slug) > 64:
        raise HTTPException(status_code=404, detail="No such restaurant.")
    try:
        return await asyncio.wait_for(
            _restaurant_profile(db, slug), timeout=QUERY_BUDGET_SECONDS,
        )
    except (TimeoutError, SQLAlchemyError):
        log.exception("Restaurant profile unavailable")
        raise HTTPException(status_code=503, detail="This kitchen is taking a moment.") from None


# ---------------------------------------------------------------- marketplace
#
# `/search` answers a keystroke and `/places` answers a sentence. This answers
# neither: it is what a diner sees when they arrive having asked for nothing at
# all, which until now was a blank prompt and four suggestion chips.
#
# The ranking lives in `app/discovery/market.py`, including the reason it is
# built the way it is. Everything here is transport.


class MarketCard(BaseModel):
    """One kitchen on the marketplace."""

    slug: str
    name: str
    cuisine: str | None
    locality: str | None
    distance_km: float | None
    whatsapp_phone: str | None
    is_demo: bool

    open_now: bool | None
    opens_at: str | None
    hours: str | None

    #: The three-tier cover, resolved server-side so every client agrees:
    #: the kitchen's own photo, else the first dish photo that exists, else
    #: null and the card draws a typographic cover keyed off the slug.
    cover_image_url: str | None
    #: Cheapest available dish, for "from ₹120". Null when the menu is empty.
    from_paise: int | None
    veg_only: bool
    #: Joined recently enough to hold a guaranteed slot on the "new" rail.
    is_new: bool


class MarketRail(BaseModel):
    key: str
    title: str
    #: Rendered behind "Why these?". Shipped with every rail rather than
    #: written into the frontend, so the explanation cannot drift away from the
    #: code that actually did the ranking.
    why: str
    #: ⚠️ False on every browse band. A client must not present, count or log a
    #: browse band as a recommendation — that distinction is the radius rule.
    is_recommendation: bool
    cards: list[MarketCard]


class MarketOut(BaseModel):
    rails: list[MarketRail]
    radius_km: float
    browse_km: float
    window: str
    located: bool


def _card(listing: market.Listing) -> MarketCard:
    restaurant = listing.restaurant
    return MarketCard(
        slug=restaurant.slug,
        name=restaurant.name,
        cuisine=restaurant.cuisine,
        locality=_locality(restaurant.delivery_area),
        distance_km=listing.distance_km,
        whatsapp_phone=restaurant.whatsapp_phone,
        is_demo=restaurant.is_demo,
        open_now=listing.open_now,
        opens_at=(
            restaurant.opens_at.strftime("%H:%M") if restaurant.opens_at else None
        ),
        hours=restaurant.hours,
        cover_image_url=listing.cover_image_url or listing.dish_photo_url,
        from_paise=listing.from_paise,
        veg_only=listing.veg_only,
        is_new=listing.is_new,
    )


@router.get(
    "/market",
    response_model=MarketOut,
    dependencies=[Depends(limiter(_LIMIT, "searches"))],
)
async def marketplace(
    db: SessionDep,
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
    seed: Annotated[str, Query(max_length=64)] = "",
) -> MarketOut:
    """The `/dine` marketplace: rails of kitchens, in the order to render them.

    ⚠️ `seed` IS A ROTATION KEY, NOT AN IDENTITY. The browser makes one up per
    visit and forgets it when the tab closes; nothing is stored against it and
    nothing about the diner is inferred from it. It orders kitchens WITHIN a
    tier and can never move one across a distance band, so it cannot be used to
    buy placement — see `market._rotation_key`.

    Bounded at 64 characters because it is only ever hashed, and an unbounded
    query parameter on an unauthenticated endpoint is somebody's afternoon.

    Coordinates are optional. Without them the page is a labelled city-wide
    browse and NOTHING on it is a recommendation — a recommendation this
    product cannot place inside the radius is not one it is allowed to make.
    """
    try:
        page = await asyncio.wait_for(
            market.market(db, lat=lat, lng=lng, seed=seed),
            timeout=QUERY_BUDGET_SECONDS,
        )
    except TimeoutError:
        log.warning("marketplace timed out")
        raise HTTPException(status_code=503, detail="Search is busy.") from None
    except SQLAlchemyError:
        log.exception("marketplace failed")
        raise HTTPException(status_code=503, detail="Search is busy.") from None

    return MarketOut(
        rails=[
            MarketRail(
                key=rail.key,
                title=rail.title,
                why=rail.why,
                is_recommendation=rail.is_recommendation,
                cards=[_card(listing) for listing in rail.listings],
            )
            for rail in page.rails
        ],
        radius_km=page.radius_km,
        browse_km=page.browse_km,
        window=page.window,
        located=page.located,
    )
