"""Decay, thresholds, aggregation and the large-order damping.

These are the numbers that decide whether a diner sees a personalised
suggestion or the normal reply, so they are pinned rather than left to whatever
the constants happen to be.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models.taste import Polarity
from app.taste.graph import (
    HALF_LIFE_DAYS,
    MIN_SCORE,
    SHORTLIST_SIZE,
    get_or_create_diner,
    profile_for,
    record,
)

DINER = "919000000005"


async def _record_at(db, diner, key, restaurant, when, *, times=2, weight=1.0):
    for _ in range(times):
        await record(
            db, diner_id=diner.id, node_key=key, polarity=Polarity.likes,
            weight=weight, restaurant_id=restaurant.id, observed_at=when,
        )
    await db.commit()


async def test_a_recent_taste_outranks_an_old_one(db, restaurant_a):
    diner = await get_or_create_diner(db, DINER)
    now = datetime.now(UTC)
    await _record_at(db, diner, "creamy", restaurant_a, now)
    await _record_at(
        db, diner, "spicy", restaurant_a, now - timedelta(days=HALF_LIFE_DAYS * 3)
    )

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    keys = [n.key for n in profile.likes]
    assert keys[0] == "creamy", f"decay did not reorder: {keys}"


async def test_a_taste_decays_below_the_surfacing_floor(db, restaurant_a):
    """A year-old habit should fade rather than follow someone forever."""
    diner = await get_or_create_diner(db, DINER)
    await _record_at(
        db, diner, "creamy", restaurant_a,
        datetime.now(UTC) - timedelta(days=HALF_LIFE_DAYS * 8),
        weight=1.0,
    )
    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.is_empty()


async def test_new_evidence_refreshes_an_old_edge(db, restaurant_a):
    """Decay is measured from the newest evidence, which is the right semantic:
    a taste re-confirmed last week is current however long ago it began."""
    diner = await get_or_create_diner(db, DINER)
    old = datetime.now(UTC) - timedelta(days=HALF_LIFE_DAYS * 6)
    await _record_at(db, diner, "creamy", restaurant_a, old)
    assert (
        await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    ).is_empty()

    await _record_at(db, diner, "creamy", restaurant_a, datetime.now(UTC), times=1)
    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert "creamy" in {n.key for n in profile.likes}


async def test_evidence_from_two_restaurants_aggregates(db, restaurant_a, restaurant_b):
    """One row per source restaurant, summed at read. The provenance survives
    and the score reflects both."""
    from app.taste import consent
    from app.models.taste import DinerTasteEdge
    from sqlalchemy import select

    diner = await get_or_create_diner(db, DINER)
    now = datetime.now(UTC)
    await _record_at(db, diner, "creamy", restaurant_a, now, times=1)
    await _record_at(db, diner, "creamy", restaurant_b, now, times=1)
    await consent.grant(db, DINER)

    rows = (
        await db.execute(
            select(DinerTasteEdge).where(DinerTasteEdge.node_key == "creamy")
        )
    ).scalars().all()
    assert len(rows) == 2, "sources must stay separate rows"

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    creamy = next(n for n in profile.likes if n.key == "creamy")
    assert creamy.evidence_count == 2
    assert creamy.score >= MIN_SCORE
    assert creamy.cross_restaurant is True


async def test_diet_and_spice_are_singular_not_listed(db, restaurant_a):
    """A diner has one diet, not a ranked set of them."""
    diner = await get_or_create_diner(db, DINER)
    now = datetime.now(UTC)
    await _record_at(db, diner, "mild", restaurant_a, now, weight=2.0)
    await _record_at(db, diner, "medium", restaurant_a, now, weight=0.6)
    await _record_at(db, diner, "veg", restaurant_a, now)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.spice is not None and profile.spice.key == "mild"
    assert profile.diet is not None and profile.diet.key == "veg"
    listed = {n.key for n in (*profile.likes, *profile.avoids)}
    assert not ({"mild", "medium", "veg"} & listed), (
        "diet/spice must not also appear in the lists"
    )


async def test_the_shortlist_is_bounded(db, restaurant_a):
    diner = await get_or_create_diner(db, DINER)
    now = datetime.now(UTC)
    for key in ("creamy", "mild", "rich", "sweet", "paneer"):
        await _record_at(db, diner, key, restaurant_a, now)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert len(profile.shortlist) <= SHORTLIST_SIZE


async def test_a_large_order_does_not_shout_down_a_diners_own_taste(
    db, sessions, restaurant_a
):
    """A party order of everything on the menu is not six times the evidence of
    a considered order of one dish."""
    from sqlalchemy import select

    from app.models.menu import MenuItem
    from app.models.taste import DinerTasteEdge
    from app.taste import signals
    from app.taste.projector import PreferenceProjector

    ids = list(
        (
            await db.execute(
                select(MenuItem.id).where(MenuItem.restaurant_id == restaurant_a.id)
            )
        ).scalars().all()
    )

    db.add(
        signals.for_cart_change(
            diner_wa_id="919000000006", restaurant_id=restaurant_a.id,
            menu_item_ids=ids[:1], added=True,
        )
    )
    db.add(
        signals.for_cart_change(
            diner_wa_id="919000000007", restaurant_id=restaurant_a.id,
            menu_item_ids=ids, added=True,
        )
    )
    await db.commit()
    await PreferenceProjector(sessions).drain_once()

    async def _creamy_weight(wa_id: str) -> float:
        from app.models.diner import Diner

        diner = (
            await db.execute(select(Diner).where(Diner.wa_id == wa_id))
        ).scalar_one()
        row = (
            await db.execute(
                select(DinerTasteEdge).where(
                    DinerTasteEdge.diner_id == diner.id,
                    DinerTasteEdge.node_key == "creamy",
                )
            )
        ).scalar_one()
        return row.weight

    small = await _creamy_weight("919000000006")
    large = await _creamy_weight("919000000007")
    assert large > small, "more dishes should still mean more evidence"
    assert large < small * len(ids), "but not linearly more"
