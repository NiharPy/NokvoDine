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
from math import asin, cos, radians, sin, sqrt
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import String, cast, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.ratelimit import SlidingWindow, limiter
from app.core.similarity import fold, similar
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant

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


def _distance_km(
    lat1: float | None, lon1: float | None, lat2: float | None, lon2: float | None
) -> float | None:
    """Great-circle distance, or None if either point is unknown."""
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return None
    radius = 6371.0088
    p1, p2 = radians(lat1), radians(lat2)
    a = (
        sin((p2 - p1) / 2) ** 2
        + cos(p1) * cos(p2) * sin(radians(lon2 - lon1) / 2) ** 2
    )
    return round(2 * radius * asin(sqrt(a)), 1)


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
    if not restaurants and tokens:
        rows = (
            (await db.execute(select(Restaurant).limit(FUZZY_SCAN)))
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
            for r in rows
            if _fuzzy_hit(tokens, f"{r.name} {r.cuisine or ''}")
        ]

    # Rank: what the diner literally started typing first, then what is
    # closest, then alphabetically. Unknown distance sorts last rather than
    # being treated as zero — "we don't know" must never outrank "2 km away".
    restaurants.sort(
        key=lambda r: (
            0 if r.name.lower().startswith(lowered) else 1,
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
