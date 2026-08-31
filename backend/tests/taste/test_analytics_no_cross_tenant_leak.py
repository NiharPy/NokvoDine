"""⚠️ THE LOAD-BEARING TEST FOR THE SECOND READER OF THE GRAPH.

`test_no_cross_tenant_leak.py` pins this property for the diner-facing path and
its docstring says why: everything else in the taste feature is negotiable, and
a cross-tenant leak is the failure that ends a Tech Provider relationship.

`app/taste/analytics.py` is a NEW reader of the same rows, written for a
different audience — the restaurant rather than the diner — and none of that
file's assertions cover it. This is its equivalent, deliberately built on the
same two-restaurant fixture: `spice_route` and `curry_leaf` share no dish name
and overlap only in concept, so a single-tenant version of any assertion here
would be vacuously true. That is exactly how the outbox suite once "passed"
while testing nothing.

THE PROPERTY: a diner who has eaten at both restaurants contributes to each
one's analytics ONLY through that restaurant's own evidence — with consent
granted and with consent withheld, because consent is not consulted here at all
and that had better be because nothing crosses rather than because somebody
forgot to check.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.models.taste import DinerTasteEdge, Polarity
from app.taste import analytics, consent
from app.taste.graph import get_or_create_diner


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "taste_analytics_enabled", True)
    # A floor of 1 so every assertion below is about tenancy rather than about
    # suppression — a leak hidden by the cohort floor would pass silently.
    monkeypatch.setattr(settings, "taste_analytics_min_cohort", 1)


async def _edge(db, restaurant, wa_id: str, key: str):
    diner = await get_or_create_diner(db, wa_id)
    now = datetime.now(UTC) - timedelta(days=1)
    db.add(
        DinerTasteEdge(
            diner_id=diner.id, node_key=key, polarity=Polarity.likes,
            source_restaurant_id=restaurant.id, weight=1.0, evidence_count=1,
            first_observed_at=now, last_observed_at=now,
        )
    )
    await db.commit()
    return diner


def _keys(rows) -> set[str]:
    return {row.concept.key for row in rows}


async def test_evidence_from_another_restaurant_is_never_counted(
    db, restaurant_a, restaurant_b
):
    """The core assertion. One diner, two restaurants, disjoint concepts."""
    await _edge(db, restaurant_a, "919000000001", "paneer")
    await _edge(db, restaurant_b, "919000000001", "mushroom")

    a = await analytics.demand(db, restaurant_a.id)
    b = await analytics.demand(db, restaurant_b.id)

    assert "paneer" in _keys(a), "the test would be vacuous if A saw nothing"
    assert "mushroom" in _keys(b)
    assert "mushroom" not in _keys(a)
    assert "paneer" not in _keys(b)


async def test_consent_changes_nothing_because_nothing_crosses(
    db, restaurant_a, restaurant_b
):
    """⚠️ THIS IS THE ONE THAT WOULD CATCH THE DANGEROUS BUG.

    `profile_for` widens its query when a diner has consented — that is the
    whole cross-restaurant feature. If this reader ever grew the same clause,
    granting consent would silently start feeding one restaurant another's
    evidence, and every other test here would still pass.

    Analytics must be byte-identical either way.
    """
    await _edge(db, restaurant_a, "919000000002", "paneer")
    await _edge(db, restaurant_b, "919000000002", "mushroom")

    before = _keys(await analytics.demand(db, restaurant_a.id))

    await consent.grant(db, "919000000002")
    await db.commit()
    assert (await consent.status(db, "919000000002"))["shares"] is True

    after = _keys(await analytics.demand(db, restaurant_a.id))

    assert after == before
    assert "mushroom" not in after


async def test_the_gap_list_is_scoped_to_the_calling_restaurant(
    db, restaurant_a, restaurant_b
):
    """A gap is demand minus coverage. Either half crossing tenants would
    invent a hole in the wrong menu."""
    # Wanted at B only. A has no dosa either, so a leak would show as a gap.
    await _edge(db, restaurant_b, "919000000003", "dosa")

    a_gaps = {g.concept.key for g in await analytics.gaps(db, restaurant_a.id)}
    b_gaps = {g.concept.key for g in await analytics.gaps(db, restaurant_b.id)}

    assert "dosa" in b_gaps
    assert "dosa" not in a_gaps


async def test_coverage_never_counts_another_restaurants_dishes(
    db, restaurant_a, restaurant_b
):
    """The menu half. `menu_item_taste_edges.restaurant_id` is denormalised so
    the scope never joins through `menu_items` — this asserts it holds."""
    a = await analytics.coverage(db, restaurant_a.id)
    b = await analytics.coverage(db, restaurant_b.id)

    assert a and b, "both menus must be mapped or this proves nothing"

    a_dishes = {
        row.name for row in await analytics.dish_concepts(db, restaurant_a.id)
    }
    b_dishes = {
        row.name for row in await analytics.dish_concepts(db, restaurant_b.id)
    }

    assert "Paneer Butter Masala" in a_dishes
    assert "Malai Kofta" in b_dishes
    assert not (a_dishes & b_dishes), "the fixtures share no dish name"


async def test_no_response_field_can_carry_an_individual(db, restaurant_a):
    """⚠️ §26'S DEFENCE IS THAT ONLY DERIVED ATTRIBUTES EVER MOVE. This reader
    hands data to a party with a direct interest in the individual, so the
    stronger claim is asserted structurally: no field on the wire is capable of
    naming one.
    """
    from app.api.analytics import taste

    await _edge(db, restaurant_a, "919000000004", "paneer")

    payload = (await taste(db, restaurant_a.id)).model_dump_json()

    for forbidden in ("919000000004", "wa_id", "diner_id", "order", "₹"):
        assert forbidden not in payload, forbidden


async def test_emergence_is_scoped_too(db, restaurant_a, restaurant_b):
    """The trend reads the same table by a different column. It is the one most
    easily written without the tenancy clause, because `first_observed_at` feels
    like a global fact about a diner rather than a per-restaurant one."""
    await _edge(db, restaurant_b, "919000000005", "dosa")

    a = {s.concept.key for s in await analytics.emergence(db, restaurant_a.id)}
    b = {s.concept.key for s in await analytics.emergence(db, restaurant_b.id)}

    assert "dosa" in b
    assert "dosa" not in a


async def test_a_forgotten_diner_leaves_the_counts_immediately(
    db, restaurant_a
):
    """⚠️ WHY NOTHING IS MATERIALISED. `consent.forget()` is a hard delete —
    §26: "a `deleted_at` column that still holds someone's dietary history is
    not erasure". A cached rollup would survive it and keep a forgotten diner in
    the counts, which is the same failure wearing a performance excuse.
    """
    await _edge(db, restaurant_a, "919000000006", "paneer")
    assert "paneer" in _keys(await analytics.demand(db, restaurant_a.id))

    await consent.forget(db, "919000000006")
    await db.commit()

    assert "paneer" not in _keys(await analytics.demand(db, restaurant_a.id))
