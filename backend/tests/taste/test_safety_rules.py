"""The three rules in `app/taste/graph.py` that must not be traded away.

1. Allergens only ever suppress; they are never asserted.
2. Contradiction suppresses rather than resolves.
3. Hard constraints filter AFTER scoring, never as a signal inside it.

Rule 3 is the one that is routinely bolted on late and wrong. A blended score
that treats "vegetarian" as merely a heavy negative will, given a strong enough
taste match, recommend chicken to a vegetarian.
"""

from __future__ import annotations

from app.models.taste import Polarity
from app.taste import consent
from app.taste.graph import get_or_create_diner, profile_for, record
from app.taste.render import render_profile

DINER = "919000000002"


async def _edge(db, diner, key, polarity, restaurant, *, times=2, stated=False,
                weight=1.0):
    for _ in range(times):
        await record(
            db, diner_id=diner.id, node_key=key, polarity=polarity,
            weight=weight, restaurant_id=restaurant.id, stated=stated,
        )
    await db.commit()


# ------------------------------------------------------------------ rule 2
async def test_an_allergen_never_appears_in_the_rendered_profile(db, restaurant_a):
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "tree-nut", Polarity.avoids, restaurant_a, stated=True)
    await _edge(db, diner, "creamy", Polarity.likes, restaurant_a)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    block = render_profile(profile)

    assert "tree-nut" in profile.suppressed_allergens

    # No allergen NODE may appear — neither its key nor the label a renderer
    # would use. The word "allergy" itself is expected in the block: the
    # instruction forbidding safety claims is part of what makes this safe, so
    # the check is against the vocabulary, not against the topic.
    from app.models.taste import NodeType
    from app.taste.vocabulary import VOCABULARY

    lowered = block.lower()
    for node in VOCABULARY.values():
        if node.node_type is not NodeType.allergen:
            continue
        assert node.key not in lowered, f"allergen key {node.key!r} reached the prompt"
        assert node.label.lower() not in lowered, (
            f"allergen label {node.label!r} reached the prompt"
        )


async def test_an_allergen_removes_matching_dishes_from_the_shortlist(
    db, restaurant_a
):
    """Suppression is the ONLY thing an allergen may do — but it must do it.

    Paneer Butter Masala and Dal Makhani are both creamy; only the first has
    cashew, so only the first carries the derived `tree-nut` edge.
    """
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "creamy", Polarity.likes, restaurant_a)

    without = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert "Paneer Butter Masala" in {n for _i, n in without.shortlist}

    await _edge(db, diner, "tree-nut", Polarity.avoids, restaurant_a, stated=True)
    with_allergy = await profile_for(
        db, diner_wa_id=DINER, restaurant_id=restaurant_a.id
    )
    suggested = {n for _i, n in with_allergy.shortlist}
    assert "Paneer Butter Masala" not in suggested, (
        "a cashew dish was recommended to someone avoiding tree nuts"
    )
    assert "Dal Makhani" in suggested, "suppression removed more than it should"


async def test_the_prompt_forbids_claiming_allergy_safety(db, restaurant_a):
    """The rule is also stated to the model, because the shortlist is not the
    only way an answer can go wrong — a diner can simply ask."""
    from app.taste.render import PROFILE_RULES

    assert "NEVER tell a diner a dish is safe for an allergy" in PROFILE_RULES


# ------------------------------------------------------------------ rule 3
async def test_contradicted_diet_is_suppressed_not_resolved(db, restaurant_a):
    """A shared family phone is the common cause, and picking a side is wrong.

    Silence beats a confident, possibly false claim about someone's diet — for
    `jain` and `halal` it is a religious observance, not a preference.
    """
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "veg", Polarity.likes, restaurant_a, stated=True)
    await _edge(db, diner, "non-veg", Polarity.likes, restaurant_a, times=3)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.diet is None, "expected the contradiction to silence the diet"
    assert set(profile.suppressed_conflicts) >= {"veg", "non-veg"}
    assert "vegetarian" not in render_profile(profile)


async def test_the_same_node_liked_and_avoided_is_suppressed(db, restaurant_a):
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "spicy", Polarity.likes, restaurant_a)
    await _edge(db, diner, "spicy", Polarity.avoids, restaurant_a)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert "spicy" in profile.suppressed_conflicts
    assert "spicy" not in {n.key for n in (*profile.likes, *profile.avoids)}


# ------------------------------------------------------------------ rule 1
async def test_a_vegetarian_is_never_recommended_meat(db, restaurant_a):
    """The filter-not-score rule.

    The diner's strongest taste signals — spicy, crispy, hyderabadi — all point
    squarely at Chicken 65. A blended score would recommend it. Diet is a hard
    constraint, so it must not.
    """
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "veg", Polarity.likes, restaurant_a, stated=True)
    for key in ("spicy", "crispy", "hyderabadi"):
        await _edge(db, diner, key, Polarity.likes, restaurant_a, times=4, weight=2.0)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.diet is not None and profile.diet.key == "veg"
    assert "Chicken 65" not in {n for _i, n in profile.shortlist}, (
        "a taste match outweighed a stated dietary constraint"
    )


async def test_an_avoided_ingredient_removes_its_dishes(db, restaurant_b):
    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "creamy", Polarity.likes, restaurant_b)
    await _edge(db, diner, "mushroom", Polarity.avoids, restaurant_b, stated=True)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    assert "Mushroom Masala" not in {n for _i, n in profile.shortlist}


async def test_an_unavailable_dish_is_never_shortlisted(db, restaurant_a):
    """Recommending something the kitchen has turned off is a worse experience
    than not recommending at all."""
    from sqlalchemy import select

    from app.models.menu import MenuItem

    diner = await get_or_create_diner(db, DINER)
    await _edge(db, diner, "creamy", Polarity.likes, restaurant_a)

    item = (
        await db.execute(
            select(MenuItem).where(MenuItem.slug == "pbm")
        )
    ).scalar_one()
    item.available = False
    await db.commit()

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert "Paneer Butter Masala" not in {n for _i, n in profile.shortlist}
