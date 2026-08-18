"""THE load-bearing test. Everything else in this feature is negotiable.

The system's core safety property is row-level tenant isolation (README §7,
`app/core/tenancy.py`): a cross-tenant leak is the failure that ends a Tech
Provider relationship. This feature crosses that boundary deliberately, and the
thing that makes the exception defensible is that only DERIVED attributes cross
— never a restaurant name, a dish, an order, a date or an amount.

That claim is only worth as much as this file. It is written in the spirit of
`tests/test_prompt.py`'s holdout-leakage check: a permanent, mechanical assertion
that the property still holds, rather than a comment saying it should.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.diner import CONSENT_VERSION
from app.models.menu import MenuItem
from app.models.taste import Polarity
from app.taste import consent
from app.taste.graph import get_or_create_diner, profile_for, record
from app.taste.render import leaks, render_profile

DINER = "919000000001"


async def _build_profile_at_a(db, restaurant_a, *, keys=("paneer", "creamy", "mild")):
    """Give the diner a history that exists ONLY at restaurant A."""
    diner = await get_or_create_diner(db, DINER)
    for key in keys:
        # Twice, so it clears MIN_EVIDENCE and actually surfaces — a test that
        # passes because nothing was rendered proves nothing.
        for _ in range(2):
            await record(
                db, diner_id=diner.id, node_key=key, polarity=Polarity.likes,
                weight=1.0, restaurant_id=restaurant_a.id,
            )
    await db.commit()
    return diner


async def _forbidden_strings(db, restaurant_a):
    """Everything about restaurant A that must never reach restaurant B."""
    names = (
        (
            await db.execute(
                select(MenuItem.name).where(MenuItem.restaurant_id == restaurant_a.id)
            )
        )
        .scalars()
        .all()
    )
    return [restaurant_a.name, restaurant_a.slug, *names]


async def test_a_consented_profile_leaks_nothing_about_the_other_restaurant(
    db, restaurant_a, restaurant_b
):
    await _build_profile_at_a(db, restaurant_a)
    await consent.grant(db, DINER)

    profile = await profile_for(
        db, diner_wa_id=DINER, restaurant_id=restaurant_b.id
    )
    block = render_profile(profile)

    # The profile must actually have transferred, or this test is vacuous.
    assert block, "expected a profile to render at restaurant B"
    assert profile.cross_restaurant is True

    found = leaks(block, await _forbidden_strings(db, restaurant_a))
    assert not found, f"restaurant A identifiers leaked into B's prompt: {found}"


async def test_the_shortlist_contains_only_the_calling_restaurants_dishes(
    db, restaurant_a, restaurant_b
):
    """A preference formed at A may only ever surface B's own menu."""
    await _build_profile_at_a(db, restaurant_a)
    await consent.grant(db, DINER)

    profile = await profile_for(
        db, diner_wa_id=DINER, restaurant_id=restaurant_b.id
    )
    assert profile.shortlist, "expected the paneer/creamy profile to match B's menu"

    b_ids = set(
        (
            await db.execute(
                select(MenuItem.id).where(MenuItem.restaurant_id == restaurant_b.id)
            )
        )
        .scalars()
        .all()
    )
    for item_id, name in profile.shortlist:
        assert item_id in b_ids, f"{name!r} is not on the calling restaurant's menu"


async def test_the_transfer_works_without_a_shared_dish_name(
    db, restaurant_a, restaurant_b
):
    """The point of the concept layer, stated as a test.

    A likes "Paneer Butter Masala" at A. B has no dish by that name — it has
    "Malai Kofta" and "Kadai Paneer". The recommendation has to arrive anyway,
    through the shared vocabulary, or the graph is doing nothing a lookup table
    could not.
    """
    await _build_profile_at_a(db, restaurant_a, keys=("paneer", "creamy", "rich"))
    await consent.grant(db, DINER)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    suggested = {name for _id, name in profile.shortlist}

    assert suggested, "no dish transferred across restaurants"
    assert suggested & {"Malai Kofta", "Kadai Paneer"}, (
        f"expected B's paneer dishes, got {suggested}"
    )
    # And nothing from A's menu can appear even by coincidence of name.
    assert "Paneer Butter Masala" not in suggested


async def test_provenance_is_stored_but_never_rendered(db, restaurant_a, restaurant_b):
    """`source_restaurant_id` exists for consent and erasure, not for reading.

    It is real data about which tenant contributed what, so the test is that it
    survives in the database and does not survive into the prompt.
    """
    await _build_profile_at_a(db, restaurant_a)
    await consent.grant(db, DINER)

    from app.models.taste import DinerTasteEdge

    stored = (await db.execute(select(DinerTasteEdge))).scalars().all()
    assert stored and all(e.source_restaurant_id == restaurant_a.id for e in stored)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    block = render_profile(profile)
    assert str(restaurant_a.id) not in block
    assert "restaurant" not in block.lower().replace("restaurants on nokvo", "")


async def test_without_consent_another_restaurant_sees_nothing_at_all(
    db, restaurant_a, restaurant_b
):
    """Consent is a WHERE clause, not a rendering decision.

    The edges exist and are perfectly good; restaurant B simply may not read
    them. If this ever fails, the feature is shipping cross-tenant data without
    permission and must be switched off.
    """
    await _build_profile_at_a(db, restaurant_a)
    # deliberately NO consent.grant

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    assert profile.is_empty()
    assert profile.shortlist == []
    assert render_profile(profile) == ""


async def test_without_consent_the_originating_restaurant_still_sees_its_own(
    db, restaurant_a
):
    """The two-tier consent model, stated as a test.

    Within-restaurant learning needs no extra permission — it is inside the
    relationship the diner already entered. Only crossing needs asking. If this
    fails, the feature is useless to a diner who declines.
    """
    await _build_profile_at_a(db, restaurant_a)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert not profile.is_empty()
    assert profile.cross_restaurant is False
    assert render_profile(profile)


async def test_a_stale_consent_version_stops_sharing(db, restaurant_a, restaurant_b):
    """Widening what is shared must invalidate consent to the narrower thing.

    A diner agreed to a specific description of the sharing. Bumping the version
    without re-asking would make that agreement cover something it never
    described, so `shares_across_restaurants` checks the CURRENT version.
    """
    diner = await _build_profile_at_a(db, restaurant_a)
    await consent.grant(db, DINER)
    assert not (
        await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    ).is_empty()

    diner.consent_version = CONSENT_VERSION - 1
    await db.commit()

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    assert profile.is_empty(), "an outdated consent version must not share"


@pytest.mark.parametrize("needle", ["order", "ND0", "₹", "spent", "yesterday"])
async def test_no_transactional_language_can_appear(
    db, restaurant_a, restaurant_b, needle
):
    """No amounts, order codes, or timing ever cross. Belt and braces on the
    structural guarantee: the renderer has no field for these, and this proves
    no wording sneaks one in."""
    await _build_profile_at_a(db, restaurant_a)
    await consent.grant(db, DINER)

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_b.id)
    block = render_profile(profile).lower()
    assert needle.lower() not in block
