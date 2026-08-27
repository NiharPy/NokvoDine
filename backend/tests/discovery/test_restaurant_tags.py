"""Restaurant tags, and the searches that read them.

WHY THESE TESTS AND NOT JUST A COLUMN TEST. A tag that nothing searches is a
text field with extra steps, and the whole argument for adding `tags` beside
`cuisine` is that a kitchen is rarely one thing. So what is pinned here is not
that the column stores strings — it is that each of discovery's matching paths
reads it, and that a restaurant found only by a tag is described to the diner
honestly.

The endpoint functions are called directly, for the reason `test_search.py`
gives: the only dependency is the session, and an ASGI client would test
FastAPI's routing instead of the thing at risk.
"""

from __future__ import annotations

import pytest

from app.api.discovery import find_places, search
from app.discovery.query import Craving
from tests.discovery.conftest import add_item, add_restaurant

pytestmark = pytest.mark.asyncio


async def test_a_tag_finds_a_kitchen_its_cuisine_would_not(db):
    """The case the column exists for.

    Bawarchi's cuisine says "Hyderabadi" and nothing else. A diner who wants
    tiffin has no way to reach it — until the kitchen says so itself.
    """
    await add_restaurant(
        db, "bawarchi", "Bawarchi", cuisine="Hyderabadi",
        tags=["tiffin", "late-night"],
    )

    result = await search(db=db, q="tiffin")

    assert [r.slug for r in result.restaurants] == ["bawarchi"]


async def test_a_tag_match_is_attributed_to_cuisine_not_name(db):
    """`matched_on` must not claim the name matched when it plainly didn't.

    A tag is the kitchen describing what it cooks, which is the claim
    `cuisine` makes — so that is the honest attribution, and the diner reads a
    true sentence either way.
    """
    r = await add_restaurant(
        db, "mehfil", "Mehfil", cuisine="Multi-cuisine", tags=["biryani"]
    )
    await add_item(db, r, "Paneer Roll", price_paise=18000)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert [p.slug for p in found] == ["mehfil"]
    assert found[0].matched_on == "cuisine"


async def test_a_real_cuisine_still_wins_the_attribution(db):
    """Tags are checked last, so a deliberately-filled column keeps priority."""
    r = await add_restaurant(
        db, "shah-ghouse", "Shah Ghouse", cuisine="Biryani", tags=["biryani"]
    )
    await add_item(db, r, "Paneer Roll", price_paise=18000)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert found[0].matched_on == "cuisine"


async def test_a_tag_satisfies_half_of_a_two_table_craving(db):
    """"late-night biryani" is one craving spanning a dish and its kitchen.

    No dish is called "late-night" and no restaurant is called "biryani", so
    the tag is what lets the kitchen answer its half.
    """
    r = await add_restaurant(
        db, "night-kitchen", "Night Kitchen", cuisine="Hyderabadi",
        tags=["late-night"],
    )
    await add_item(db, r, "Mutton Biryani", price_paise=32000)

    found = await find_places(db, Craving(terms=("late-night", "biryani")))

    assert [p.slug for p in found] == ["night-kitchen"]


async def test_a_misspelt_tag_still_reaches_the_kitchen(db):
    """The fuzzy fallback reads tags too.

    README §25 records that one-letter variance is the norm rather than an
    edge case for Indic-language diners, so a tag that only matched exactly
    would be a tag most people miss.
    """
    await add_restaurant(db, "bawarchi", "Bawarchi", tags=["biryani"])

    result = await search(db=db, q="biriyani")

    assert [r.slug for r in result.restaurants] == ["bawarchi"]


async def test_a_kitchen_with_no_tags_is_unaffected(db):
    """Every existing row has `[]`, and nothing about it may move."""
    await add_restaurant(db, "plain", "Plain Kitchen", cuisine="Hyderabadi")

    result = await search(db=db, q="hyderabadi")

    assert [r.slug for r in result.restaurants] == ["plain"]


async def test_the_wider_haystack_does_not_match_everything(db):
    """Adding a column to the search must not turn it into a wildcard."""
    await add_restaurant(db, "bawarchi", "Bawarchi", tags=["tiffin"])

    result = await search(db=db, q="sushi")

    assert result.restaurants == []
