"""What a restaurant's own diners want, aggregated from the taste graph.

§26 built the graph for one reader: a diner's own bot, through
`graph.profile_for`. This is the second reader, and it asks a different
question — not "what does this person want, now" but "**what do my diners want
at all, and does my menu carry it**".

⚠️ THE FOUR SAFETY RULES LIVE IN `profile_for`, NOT IN THE SCHEMA, AND A FRESH
`GROUP BY` BYPASSES ALL OF THEM. Each had to be decided again here rather than
copied or forgotten:

    allergen stripping      TRANSFERS, absolutely. §26 is explicit that an
                            allergen may only ever suppress a candidate, never
                            support a claim. `diner_taste_edges` holds allergen
                            nodes and a naive aggregate reports them as
                            preferences. Excluded in the WHERE clause, using
                            `vocabulary.ALLERGEN_KEYS` — the one definition —
                            so it cannot drift from the diner path.

    contradiction           DOES NOT TRANSFER. Per diner it means one person
                            asserted both polarities, and silence beats a
                            confident wrong claim. Across diners, some liking
                            paneer and others avoiding it is THE SIGNAL. Copying
                            the rule here would delete real information.

    MIN_SCORE / MIN_EVIDENCE  REPLACED. Those bound confidence in one person's
                            profile. The aggregate's equivalent is the cohort
                            floor — a figure is shown only when enough distinct
                            diners stand behind it.

    diet / spice singular   DOES NOT TRANSFER. Per diner one diet wins. Across
                            diners the DISTRIBUTION across diet nodes is the
                            entire point of asking.

⚠️ THE METRIC IS A DINER COUNT, NOT `profile_for`'S SCORE, AND THEY ARE
DELIBERATELY DIFFERENT NUMBERS. That one is `weight * 0.5^(age_days/90)`,
computed at read time and never stored. Reproducing it in an aggregate needs
either dialect-specific `POWER` and epoch arithmetic — Postgres and the SQLite
the offline suite runs on disagree — or fetching every edge row, which
`app/api/analytics.py`'s own docstring argues against. A count is exact,
portable, indexed, and it is the number somebody can act on: "41 of your diners
want paneer" is a decision, a decayed float is not.

Staleness is handled by a WINDOW instead of decay: only edges touched within
`taste_window_days` count. One indexed comparison, and a concept nobody has
expressed in six months stops being reported.

⚠️ NOTHING IS MATERIALISED, AND THAT IS A PRIVACY REQUIREMENT RATHER THAN A
PERFORMANCE CHOICE. `consent.forget()` is a HARD delete — §26: "a `deleted_at`
column that still holds someone's dietary history is not erasure". A cached
rollup would survive that and quietly keep a forgotten diner in the counts. If
this ever gets slow the answer is the index, not a cache.

⚠️ AND EVERY QUERY IS SCOPED TO THE CALLING RESTAURANT'S OWN EVIDENCE:
`source_restaurant_id == restaurant_id`, the clause §26 calls the most important
line in the feature. Nothing here reads another tenant's rows, which is why it
asks no consent question — `app/taste/consent.py:6-16` places within-restaurant
learning inside the relationship the diner already entered.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.menu import MenuItem
from app.models.taste import (
    DinerTasteEdge,
    MenuItemTasteEdge,
    NodeType,
    Polarity,
    TasteNode,
)
from app.taste.vocabulary import ALLERGEN_KEYS

log = logging.getLogger("nokvo.taste.analytics")

#: How many concepts a chart shows before it stops being readable. Not a page
#: size — the queries are grouped and small; this is a rendering bound.
TOP_N = 12

#: The dish x concept grid stops being a grid past this.
GRID_DISHES = 8
GRID_CONCEPTS = 10

#: Weeks of history on the emergence chart.
TREND_WEEKS = 12


def _now() -> datetime:
    return datetime.now(UTC)


def _since(days: int) -> datetime:
    return _now() - timedelta(days=days)


@dataclass(frozen=True, slots=True)
class Concept:
    """One node, as the console shows it."""

    key: str
    label: str
    node_type: NodeType


@dataclass(frozen=True, slots=True)
class Coverage:
    """What this restaurant's menu carries for one concept."""

    dishes: int
    weight: float


@dataclass(frozen=True, slots=True)
class Demand:
    """What this restaurant's own diners have expressed for one concept.

    ⚠️ `diners` IS THE HEADLINE AND `suppressed` IS WHY IT MIGHT BE HIDDEN.
    Below the cohort floor the count is real but not shown — a restaurant with
    three diners must not be able to read one person's file out of an
    "aggregate".
    """

    concept: Concept
    diners: int
    avoiders: int
    suppressed: bool
    last_seen: datetime | None


@dataclass(frozen=True, slots=True)
class Gap:
    """A concept with demand, set against what the menu offers for it."""

    concept: Concept
    diners: int
    dishes: int
    suppressed: bool

    @property
    def uncovered(self) -> bool:
        return self.dishes == 0


@dataclass(frozen=True, slots=True)
class DishRow:
    """One dish and the concepts it carries, with each concept's demand."""

    menu_item_id: int
    name: str
    #: `(concept, menu weight, diners wanting it)`. Ordered by demand.
    cells: list[tuple[Concept, float, int]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Series:
    """New diners expressing one concept, per week."""

    concept: Concept
    #: `(week start, count)`, oldest first, with empty weeks present as zero so
    #: a line has no invisible gaps.
    points: list[tuple[datetime, int]] = field(default_factory=list)


def enabled() -> bool:
    return settings.taste_analytics_enabled


async def _concepts(db: AsyncSession, keys: list[str]) -> dict[str, Concept]:
    """Labels and types for a set of node keys. One query."""
    if not keys:
        return {}
    rows = (
        await db.execute(select(TasteNode).where(TasteNode.key.in_(keys)))
    ).scalars().all()
    return {
        node.key: Concept(key=node.key, label=node.label, node_type=node.node_type)
        for node in rows
    }


# --------------------------------------------------------------- the menu side


async def coverage(db: AsyncSession, restaurant_id: int) -> dict[str, Coverage]:
    """What this restaurant's own menu carries, by concept.

    No diner is involved and no consent question arises — these are the
    restaurant's own dishes, mapped into the shared vocabulary by
    `app/taste/mapper.py`. Rides `ix_menu_item_taste_edges_restaurant`
    (`restaurant_id, node_key`).

    ⚠️ AVAILABLE DISHES ONLY. A sold-out dish is not coverage: a diner who
    wants paneer tonight cannot order the paneer that is off. Counting it would
    make a gap disappear on paper while it is still open in the kitchen.
    """
    rows = (
        await db.execute(
            select(
                MenuItemTasteEdge.node_key,
                func.count(func.distinct(MenuItemTasteEdge.menu_item_id)),
                func.coalesce(func.sum(MenuItemTasteEdge.weight), 0.0),
            )
            .join(MenuItem, MenuItem.id == MenuItemTasteEdge.menu_item_id)
            .where(
                MenuItemTasteEdge.restaurant_id == restaurant_id,
                MenuItem.available.is_(True),
            )
            .group_by(MenuItemTasteEdge.node_key)
        )
    ).all()

    return {
        str(key): Coverage(dishes=int(dishes), weight=float(weight))
        for key, dishes, weight in rows
    }


# -------------------------------------------------------------- the diner side


async def demand(
    db: AsyncSession, restaurant_id: int, *, window_days: int | None = None
) -> list[Demand]:
    """What this restaurant's own diners want, by concept, most-wanted first.

    ⚠️ ALLERGENS ARE EXCLUDED IN THE `WHERE` CLAUSE, NOT FILTERED AFTERWARDS.
    Filtering after is a filter somebody removes while refactoring; excluding in
    the query means an allergen node has no path into this result at all. §26:
    an allergen may only ever suppress, never support a claim.

    ⚠️ SCOPED TO THIS RESTAURANT'S OWN EVIDENCE. Nothing another restaurant
    learned about this diner is read, which is what makes this need no consent
    beyond the relationship the diner already entered.
    """
    window = window_days if window_days is not None else settings.taste_window_days
    floor = settings.taste_analytics_min_cohort

    rows = (
        await db.execute(
            select(
                DinerTasteEdge.node_key,
                DinerTasteEdge.polarity,
                func.count(func.distinct(DinerTasteEdge.diner_id)),
                func.max(DinerTasteEdge.last_observed_at),
            )
            .where(
                DinerTasteEdge.source_restaurant_id == restaurant_id,
                DinerTasteEdge.node_key.notin_(sorted(ALLERGEN_KEYS)),
                DinerTasteEdge.last_observed_at >= _since(window),
            )
            .group_by(DinerTasteEdge.node_key, DinerTasteEdge.polarity)
        )
    ).all()

    likes: dict[str, int] = {}
    avoids: dict[str, int] = {}
    seen: dict[str, datetime] = {}
    for key, polarity, count, last in rows:
        key = str(key)
        target = likes if polarity is Polarity.likes else avoids
        target[key] = target.get(key, 0) + int(count)
        if last is not None:
            previous = seen.get(key)
            seen[key] = last if previous is None or last > previous else previous

    concepts = await _concepts(db, sorted(set(likes) | set(avoids)))

    out = [
        Demand(
            concept=concepts[key],
            diners=likes.get(key, 0),
            avoiders=avoids.get(key, 0),
            # ⚠️ THE FLOOR IS ON THE LIKING COHORT, which is the number the page
            # leads with. A concept two people avoid and forty want is not a
            # disclosure risk; the small side is shown only alongside a large one.
            suppressed=likes.get(key, 0) < floor,
            last_seen=seen.get(key),
        )
        for key in (set(likes) | set(avoids))
        if key in concepts
    ]
    out.sort(key=lambda d: (-d.diners, d.concept.label))
    return out


# ------------------------------------------------------------------- the join


async def gaps(db: AsyncSession, restaurant_id: int) -> list[Gap]:
    """Demand set against menu coverage. The two-hop question.

    This is the one thing no aggregate over `orders` can produce: it needs the
    diner's concepts and the menu's concepts to meet in the same vocabulary,
    which is what §26 built and what makes the vocabulary being CLOSED the
    load-bearing property. If restaurant A could mint "creamy-ish" and B "extra
    creamy", nothing here would ever line up.

    Uncovered demand sorts first, then by how many diners want it.
    """
    wanted = await demand(db, restaurant_id)
    carried = await coverage(db, restaurant_id)

    out = [
        Gap(
            concept=item.concept,
            diners=item.diners,
            dishes=carried.get(item.concept.key, Coverage(0, 0.0)).dishes,
            suppressed=item.suppressed,
        )
        for item in wanted
        if item.diners > 0
    ]
    out.sort(key=lambda g: (g.dishes > 0, -g.diners, g.concept.label))
    return out


async def dish_concepts(
    db: AsyncSession, restaurant_id: int, *, limit: int = GRID_DISHES
) -> list[DishRow]:
    """Each of this restaurant's dishes, and the demand behind its concepts.

    The bridge between the existing top-items list — which says what sold — and
    the graph, which says why. A dish whose concepts nobody wants is a dish
    selling on something the graph cannot see; a dish loaded with wanted
    concepts that is NOT selling is a listing problem rather than a menu one.
    """
    wanted = {item.concept.key: item for item in await demand(db, restaurant_id)}

    rows = (
        await db.execute(
            select(MenuItem, MenuItemTasteEdge.node_key, MenuItemTasteEdge.weight)
            .join(MenuItemTasteEdge, MenuItemTasteEdge.menu_item_id == MenuItem.id)
            .where(
                MenuItemTasteEdge.restaurant_id == restaurant_id,
                MenuItem.available.is_(True),
                # ⚠️ ALLERGENS ARE EXCLUDED ON THE MENU SIDE TOO, AND THIS WAS
                # A REAL HOLE. The demand query has always excluded them; this
                # one did not, so `dairy` — implied by paneer, and legitimately
                # on the restaurant's own dish — became a column in the grid.
                # Harmless-looking, because demand for an allergen is always
                # zero, so the column was all dots. But a grid that lists
                # allergens next to counts reads as an assertion about them,
                # which is the one thing §26 says the graph may never make.
                MenuItemTasteEdge.node_key.notin_(sorted(ALLERGEN_KEYS)),
            )
        )
    ).all()

    by_dish: dict[int, tuple[MenuItem, list[tuple[str, float]]]] = {}
    for item, key, weight in rows:
        entry = by_dish.setdefault(item.id, (item, []))
        entry[1].append((str(key), float(weight)))

    concepts = await _concepts(
        db, sorted({key for _, pairs in by_dish.values() for key, _ in pairs})
    )

    out: list[DishRow] = []
    for item, pairs in by_dish.values():
        cells = [
            (
                concepts[key],
                weight,
                0 if wanted.get(key) is None or wanted[key].suppressed
                else wanted[key].diners,
            )
            for key, weight in pairs
            if key in concepts
        ]
        cells.sort(key=lambda cell: (-cell[2], -cell[1], cell[0].label))
        out.append(
            DishRow(
                menu_item_id=item.id,
                name=item.name,
                cells=cells[:GRID_CONCEPTS],
            )
        )

    # Dishes carrying the most wanted concepts first — the grid reads top-left.
    out.sort(key=lambda row: (-sum(c[2] for c in row.cells), row.name))
    return out[:limit]


def grid_columns(dishes: list[DishRow], *, limit: int = 8) -> list[Concept]:
    """Which concepts the grid gets columns for.

    ⚠️ BY DEMAND FIRST, NOT BY HOW OFTEN A CONCEPT APPEARS ON THE MENU. Ranking
    by menu frequency fills the grid with whatever the mapper tags everything
    with — `budget`, `eats meat`, `vegetarian` — which is a column of dots and
    tells the restaurant nothing. The grid is for reading demand against dishes,
    so the concepts people actually want get the columns.
    """
    wanted: dict[str, tuple[Concept, int, int]] = {}
    for dish in dishes:
        for concept, _weight, diners in dish.cells:
            seen = wanted.get(concept.key)
            wanted[concept.key] = (
                concept,
                max(diners, seen[1] if seen else 0),
                (seen[2] if seen else 0) + 1,
            )

    ordered = sorted(
        wanted.values(), key=lambda row: (-row[1], -row[2], row[0].label)
    )
    return [concept for concept, _, _ in ordered[:limit]]


async def emergence(
    db: AsyncSession, restaurant_id: int, *, weeks: int = TREND_WEEKS
) -> list[Series]:
    """New diners expressing each concept, per week.

    ⚠️ FROM `first_observed_at`, NOT `last_observed_at`, AND THE DIFFERENCE IS
    THE WHOLE MEANING. Last-observed would count the same regulars again every
    week and read as growth. First-observed answers "how many NEW people started
    wanting this", which is the number a menu decision turns on.

    Bucketed in Python rather than SQL: week extraction is dialect-specific
    (`to_char` vs `strftime`) and the row set here is one restaurant's edges
    inside the window, already narrowed by the same index the demand query uses.
    """
    floor = settings.taste_analytics_min_cohort
    start = _now() - timedelta(weeks=weeks)

    rows = (
        await db.execute(
            select(
                DinerTasteEdge.node_key,
                DinerTasteEdge.diner_id,
                DinerTasteEdge.first_observed_at,
            ).where(
                DinerTasteEdge.source_restaurant_id == restaurant_id,
                DinerTasteEdge.polarity == Polarity.likes,
                DinerTasteEdge.node_key.notin_(sorted(ALLERGEN_KEYS)),
                DinerTasteEdge.first_observed_at >= start,
            )
        )
    ).all()

    # One diner counts once per concept, on the week they first expressed it.
    firsts: dict[tuple[str, int], datetime] = {}
    for key, diner_id, first in rows:
        if first is None:
            continue
        seen = firsts.get((str(key), int(diner_id)))
        if seen is None or first < seen:
            firsts[(str(key), int(diner_id))] = first

    def week_of(moment: datetime) -> datetime:
        moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        monday = moment - timedelta(days=moment.weekday())
        return monday.replace(hour=0, minute=0, second=0, microsecond=0)

    buckets: dict[str, dict[datetime, int]] = {}
    for (key, _diner), first in firsts.items():
        buckets.setdefault(key, {})
        week = week_of(first)
        buckets[key][week] = buckets[key].get(week, 0) + 1

    totals = {key: sum(weeks_.values()) for key, weeks_ in buckets.items()}
    top = [key for key in sorted(totals, key=lambda k: -totals[k]) if totals[key] >= floor]
    concepts = await _concepts(db, top)

    # ⚠️ THE CURRENT WEEK IS EXCLUDED, AND IT IS NOT AN OFF-BY-ONE. A partial
    # week always reads as a collapse — every series dives to near zero on the
    # right-hand edge — and a chart whose last point is guaranteed to look like
    # a crash is a chart nobody can use. Complete weeks only; the caption says
    # so.
    #
    # Every week in between is present including empty ones, because a line
    # with invisible gaps reads as a drop to zero rather than as no data.
    last_complete = week_of(_now()) - timedelta(weeks=1)
    spine = [last_complete - timedelta(weeks=n) for n in range(weeks - 1, -1, -1)]

    return [
        Series(
            concept=concepts[key],
            points=[(week, buckets[key].get(week, 0)) for week in spine],
        )
        for key in top
        if key in concepts
    ]
