"""The restaurant's view of the graph, and the rules a `GROUP BY` would break.

⚠️ THE FOUR SAFETY RULES LIVE IN `graph.profile_for`, NOT IN THE SCHEMA. A fresh
aggregate over `diner_taste_edges` bypasses every one of them, so each was
decided again for this reader rather than copied or forgotten. This file pins
all four decisions — including the two that deliberately do NOT carry over,
because a later reader "fixing the inconsistency" would delete real signal.

    allergen stripping      transfers, absolutely
    contradiction           does NOT — across diners, disagreement is the signal
    score / evidence floor  replaced by the cohort floor
    diet / spice singular   does NOT — the distribution is the point
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.models.taste import DinerTasteEdge, NodeType, Polarity
from app.taste import analytics
from app.taste.graph import get_or_create_diner


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "taste_analytics_enabled", True)
    monkeypatch.setattr(settings, "taste_analytics_min_cohort", 3)
    monkeypatch.setattr(settings, "taste_window_days", 180)


async def _edge(
    db, restaurant, *, wa_id: str, key: str,
    polarity: Polarity = Polarity.likes, days_ago: float = 1.0,
):
    """One diner holding one concept at one restaurant."""
    diner = await get_or_create_diner(db, wa_id)
    when = datetime.now(UTC) - timedelta(days=days_ago)
    db.add(
        DinerTasteEdge(
            diner_id=diner.id,
            node_key=key,
            polarity=polarity,
            source_restaurant_id=restaurant.id,
            weight=1.0,
            evidence_count=1,
            first_observed_at=when,
            last_observed_at=when,
        )
    )
    await db.commit()


async def _cohort(db, restaurant, key: str, n: int, **kwargs):
    for i in range(n):
        await _edge(db, restaurant, wa_id=f"9190000{i:04d}", key=key, **kwargs)


# ------------------------------------------------------------ the allergen rule


async def test_allergen_nodes_never_reach_the_restaurant(db, restaurant_a):
    """⚠️ THE RULE THAT DOES NOT SURVIVE A NAIVE `GROUP BY`.

    §26: an allergen may only ever SUPPRESS a candidate, never support a claim.
    `diner_taste_edges` holds allergen nodes — `paneer` implies `dairy` — and an
    aggregate that grouped by `node_key` would report "12 of your diners like
    dairy", which is both meaningless and the one thing the graph promised never
    to assert.
    """
    await _cohort(db, restaurant_a, "dairy", 10)
    await _cohort(db, restaurant_a, "tree-nut", 10)
    await _cohort(db, restaurant_a, "paneer", 10)

    wanted = await analytics.demand(db, restaurant_a.id)
    keys = {item.concept.key for item in wanted}

    assert "paneer" in keys, "the test would be vacuous if nothing came back"
    assert "dairy" not in keys
    assert "tree-nut" not in keys
    assert not any(
        item.concept.node_type is NodeType.allergen for item in wanted
    )


async def test_allergens_are_absent_from_every_surface(db, restaurant_a):
    """Excluded in the WHERE clause, so there is no path into any of them."""
    await _cohort(db, restaurant_a, "dairy", 10)
    await _cohort(db, restaurant_a, "paneer", 10)

    for row in await analytics.gaps(db, restaurant_a.id):
        assert row.concept.node_type is not NodeType.allergen
    for series in await analytics.emergence(db, restaurant_a.id):
        assert series.concept.node_type is not NodeType.allergen

    # ⚠️ THE MENU SIDE TOO, AND THIS ONE WAS A REAL HOLE. `dairy` is implied by
    # paneer and sits legitimately on the restaurant's own dish, so the dish
    # query surfaced it as a grid column while the demand query excluded it.
    # It looked harmless — demand for an allergen is always zero, so the column
    # was all dots — but a grid listing allergens beside counts reads as an
    # assertion about them, which is the one claim §26 forbids.
    dishes = await analytics.dish_concepts(db, restaurant_a.id)
    assert dishes, "vacuous unless the menu actually mapped"
    for row in dishes:
        for concept, _weight, _diners in row.cells:
            assert concept.node_type is not NodeType.allergen, concept.key
    for concept in analytics.grid_columns(dishes):
        assert concept.node_type is not NodeType.allergen


# ------------------------------------------- the rules that must NOT carry over


async def test_disagreement_is_reported_rather_than_suppressed(db, restaurant_a):
    """⚠️ CONTRADICTION SUPPRESSION DOES NOT TRANSFER, AND COPYING IT WOULD
    DELETE THE SIGNAL.

    In `profile_for` both polarities on one node means ONE PERSON asserted both
    — a shared family phone — and silence beats a confident wrong claim. Across
    diners it means some of your customers want mushroom and others will not
    touch it, which is exactly the sort of thing a menu decision turns on.
    """
    await _cohort(db, restaurant_a, "mushroom", 6)
    await _cohort(
        db, restaurant_a, "mushroom", 4, polarity=Polarity.avoids,
    )

    mushroom = next(
        item for item in await analytics.demand(db, restaurant_a.id)
        if item.concept.key == "mushroom"
    )

    assert mushroom.diners == 6
    assert mushroom.avoiders == 4


async def test_the_whole_diet_distribution_is_reported(db, restaurant_a):
    """⚠️ DIET SINGULARITY DOES NOT TRANSFER EITHER. Per diner one diet wins;
    across diners the split between them is the number somebody is asking for."""
    await _cohort(db, restaurant_a, "veg", 8)
    await _cohort(db, restaurant_a, "vegan", 4, days_ago=2)
    await _cohort(db, restaurant_a, "jain", 3, days_ago=3)

    diets = {
        item.concept.key: item.diners
        for item in await analytics.demand(db, restaurant_a.id)
        if item.concept.node_type is NodeType.diet
    }

    assert diets == {"veg": 8, "vegan": 4, "jain": 3}


# ------------------------------------------------------------ the cohort floor


async def test_a_figure_below_the_floor_is_suppressed(db, restaurant_a):
    """A restaurant with two diners holding a concept is reading one person's
    file with a rounding error. The floor is on the figure, not the page."""
    await _cohort(db, restaurant_a, "paneer", 2)
    await _cohort(db, restaurant_a, "biryani", 5, days_ago=2)

    by_key = {i.concept.key: i for i in await analytics.demand(db, restaurant_a.id)}

    assert by_key["paneer"].suppressed is True
    assert by_key["biryani"].suppressed is False
    assert by_key["biryani"].diners == 5


async def test_the_suppressed_count_never_leaves_the_server(
    db, restaurant_a, monkeypatch
):
    """⚠️ ZEROED IN THE RESPONSE, NOT HIDDEN IN THE BROWSER. Sending the real
    number with a "hide me" flag beside it puts it in the page source, where the
    floor protects nobody."""
    from app.api.analytics import taste
    from app.core.tenancy import current_restaurant_id  # noqa: F401

    await _cohort(db, restaurant_a, "paneer", 2)

    payload = await taste(db, restaurant_a.id)
    paneer = next(d for d in payload.demand if d.concept.key == "paneer")

    assert paneer.suppressed is True
    assert paneer.diners == 0, "the true count was serialised anyway"


# ----------------------------------------------------------------- the window


async def test_a_taste_nobody_has_expressed_in_months_drops_out(db, restaurant_a):
    """⚠️ THE WINDOW REPLACES DECAY RATHER THAN APPROXIMATING IT. `profile_for`
    scores one diner with `weight * 0.5^(age/90)` at read time and stores
    nothing; an aggregate cannot reproduce that portably. A window is exact and
    answers the question this page is actually asking."""
    await _cohort(db, restaurant_a, "biryani", 5, days_ago=1)
    await _cohort(db, restaurant_a, "korma", 5, days_ago=400)

    keys = {i.concept.key for i in await analytics.demand(db, restaurant_a.id)}

    assert "biryani" in keys
    assert "korma" not in keys


# ------------------------------------------------------------------- the gaps


async def test_a_wanted_concept_with_no_dish_is_the_headline(db, restaurant_a):
    """The two-hop question, and the one thing no aggregate over `orders` can
    answer: it needs the diner's concepts and the menu's concepts to meet in the
    same closed vocabulary."""
    # Spice Route has no dosa and no idli.
    await _cohort(db, restaurant_a, "dosa", 7)
    # ...but plenty of creamy dishes.
    await _cohort(db, restaurant_a, "creamy", 7, days_ago=2)

    holes = await analytics.gaps(db, restaurant_a.id)
    by_key = {g.concept.key: g for g in holes}

    assert by_key["dosa"].dishes == 0
    assert by_key["dosa"].uncovered is True
    assert by_key["creamy"].dishes > 0
    assert by_key["creamy"].uncovered is False
    # Uncovered demand sorts first — it is the actionable half.
    assert holes[0].uncovered is True


async def test_coverage_ignores_a_dish_that_is_off(db, restaurant_a):
    """⚠️ A SOLD-OUT DISH IS NOT COVERAGE. Counting it makes a gap disappear on
    paper while it is still open in the kitchen."""
    from sqlalchemy import select

    from app.models.menu import MenuItem

    before = await analytics.coverage(db, restaurant_a.id)
    assert before["creamy"].dishes >= 2

    items = (
        await db.execute(
            select(MenuItem).where(MenuItem.restaurant_id == restaurant_a.id)
        )
    ).scalars().all()
    for item in items:
        item.available = False
    await db.commit()

    after = await analytics.coverage(db, restaurant_a.id)
    assert after == {}


# ------------------------------------------------------------ the other surfaces


async def test_a_dish_carries_the_demand_behind_its_concepts(db, restaurant_a):
    """The bridge between "what sold" and "why"."""
    await _cohort(db, restaurant_a, "creamy", 9)

    rows = await analytics.dish_concepts(db, restaurant_a.id)
    names = [row.name for row in rows]

    assert "Paneer Butter Masala" in names
    creamy_cells = [
        cell
        for row in rows
        for cell in row.cells
        if cell[0].key == "creamy"
    ]
    assert creamy_cells and all(cell[2] == 9 for cell in creamy_cells)


async def test_emergence_counts_new_diners_not_returning_ones(db, restaurant_a):
    """⚠️ FROM `first_observed_at`, AND THE DIFFERENCE IS THE WHOLE MEANING.
    Last-observed would count the same regulars every week and read as growth.
    """
    # Five diners who first wanted biryani five weeks ago and were seen since.
    for i in range(5):
        diner = await get_or_create_diner(db, f"91911100{i:03d}")
        first = datetime.now(UTC) - timedelta(weeks=5)
        db.add(
            DinerTasteEdge(
                diner_id=diner.id, node_key="biryani", polarity=Polarity.likes,
                source_restaurant_id=restaurant_a.id, weight=3.0, evidence_count=3,
                first_observed_at=first,
                last_observed_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
    await db.commit()

    series = await analytics.emergence(db, restaurant_a.id)
    biryani = next(s for s in series if s.concept.key == "biryani")

    assert sum(count for _, count in biryani.points) == 5, "counted more than once"
    # Every week present, so a line has no invisible gaps.
    assert len(biryani.points) == analytics.TREND_WEEKS


# -------------------------------------------------------------------- the flag


async def test_the_route_says_it_is_off_rather_than_erroring(
    db, restaurant_a, monkeypatch
):
    """A switched-off feature is a state to explain, not an error to interpret."""
    from app.api.analytics import taste

    monkeypatch.setattr(settings, "taste_analytics_enabled", False)
    await _cohort(db, restaurant_a, "paneer", 10)

    payload = await taste(db, restaurant_a.id)

    assert payload.enabled is False
    assert payload.demand == []
    assert payload.gaps == []
