"""A menu pasted as JSON.

⚠️ NO REVIEW STEP, AND SOMETHING HAS TO REPLACE IT. The PDF importer stages an
extractor's guesses and waits for a human to tick them, because a guessed price
must never reach a diner. This path has no extractor — the operator typed the
JSON — so the review would be the same list they just pasted. Three rules stand
in for it, and each has a test here:

    a duplicate is skipped and NAMED      nothing on the menu can change
    the price bound refuses paise         the mistake this format invites
    one transaction                       a half-imported menu is worse than none
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import MenuCategory, MenuItem, UserRole
from app.schemas.menu_json import MAX_PRICE_RUPEES


@pytest.fixture
async def staff(client, make_user, sign_in):
    sign_in(client, await make_user("staff", role=UserRole.superadmin))


def _url(restaurant_id: int) -> str:
    return f"/api/admin/restaurants/{restaurant_id}/menu-json"


BIRYANI = {
    "category": "Biryani",
    "name": "Chicken Biryani",
    "price": 380,
    "description": "Dum-cooked with seeraga samba rice.",
    "veg": False,
    "spice": "medium",
    "tags": ["aromatic", "hyderabadi"],
    "ingredients": ["chicken", "saffron", "onion"],
}
NAAN = {"category": "Breads", "name": "Butter Naan", "price": 80, "veg": True}


async def _items(db, restaurant_id: int) -> list[MenuItem]:
    return list(
        (
            await db.execute(
                select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
            )
        )
        .scalars()
        .all()
    )


# ------------------------------------------------------------------ the paste


async def test_a_menu_lands_in_one_shot(client, db, restaurant, staff):
    response = await client.post(_url(restaurant.id), json=[BIRYANI, NAAN])

    assert response.status_code == 200
    body = response.json()
    assert body["added"] == 2
    assert body["skipped"] == 0
    assert body["categories_created"] == 2

    items = {item.name: item for item in await _items(db, restaurant.id)}
    assert set(items) == {"Chicken Biryani", "Butter Naan"}


async def test_the_price_is_rupees_and_is_stored_as_paise(
    client, db, restaurant, staff
):
    """⚠️ THE ONE BOUNDARY IN THIS CODEBASE WHERE MONEY IS NOT PAISE, because a
    human is typing it off a menu card that says ₹380."""
    await client.post(_url(restaurant.id), json=[{**BIRYANI, "price": 380.5}])

    (item,) = await _items(db, restaurant.id)
    assert item.price_paise == 38050


async def test_paise_pasted_as_rupees_is_refused(client, db, restaurant, staff):
    """⚠️ THE MISTAKE THIS FORMAT INVITES. `38000` meaning ₹380 is the obvious
    slip for anybody who has seen `price_paise` elsewhere here, and without the
    bound it produces a ₹38,000 biryani a diner is eventually quoted."""
    response = await client.post(
        _url(restaurant.id), json=[{**BIRYANI, "price": 38000}]
    )

    assert response.status_code == 422
    assert await _items(db, restaurant.id) == []
    assert str(MAX_PRICE_RUPEES) in response.json()["detail"] or "price" in (
        response.json()["detail"]
    )


async def test_the_fields_the_taste_graph_reads_survive(
    client, db, restaurant, staff
):
    """⚠️ `tags` AND `ingredients` ARE NOT DECORATION. `app/taste/mapper.py`
    maps a dish onto the vocabulary almost entirely from those two columns plus
    `veg` and `spice`. Dropping them would create dishes the knowledge graph
    cannot see — a silent hole in everything built on it."""
    await client.post(_url(restaurant.id), json=[BIRYANI])

    (item,) = await _items(db, restaurant.id)
    assert item.tags == ["aromatic", "hyderabadi"]
    assert item.ingredients == ["chicken", "saffron", "onion"]
    assert item.veg is False
    assert item.spice == "medium"


# ------------------------------------------------------------- what is refused


async def test_a_dish_already_on_the_menu_is_skipped_and_named(
    client, db, restaurant, staff
):
    """⚠️ SKIPPED, NOT UPDATED. No paste can silently change a price a diner is
    being quoted. Named in the result, so "1 skipped" is an answer rather than
    an investigation."""
    await client.post(_url(restaurant.id), json=[BIRYANI])
    response = await client.post(
        _url(restaurant.id), json=[{**BIRYANI, "price": 999}, NAAN]
    )

    body = response.json()
    assert body["added"] == 1
    assert body["skipped"] == 1
    assert body["skipped_items"] == [
        {"name": "Chicken Biryani", "reason": "already on the menu"}
    ]

    # And the original price is untouched.
    items = {i.name: i for i in await _items(db, restaurant.id)}
    assert items["Chicken Biryani"].price_paise == 38000


async def test_matching_is_on_case_and_spacing_only(client, db, restaurant, staff):
    """⚠️ NOT FUZZY. "Paneer Tikka" and "Paneer Tikka Masala" are two dishes,
    and any matcher loose enough to unify them is one that loses menus."""
    await client.post(_url(restaurant.id), json=[BIRYANI])

    body = (
        await client.post(
            _url(restaurant.id),
            json=[
                {**BIRYANI, "name": "  chicken   biryani  "},
                {**BIRYANI, "name": "Chicken Biryani Special"},
            ],
        )
    ).json()

    assert body["skipped"] == 1, "spacing and case must match"
    assert body["added"] == 1, "a longer name is a different dish"


async def test_a_dish_listed_twice_in_one_paste_is_added_once(
    client, db, restaurant, staff
):
    """A mistake in the paste, not in the menu. Importing both would produce two
    rows differing only by a slug suffix."""
    body = (await client.post(_url(restaurant.id), json=[BIRYANI, BIRYANI])).json()

    assert body["added"] == 1
    assert body["skipped_items"][0]["reason"] == "listed twice in this paste"


async def test_a_bad_price_names_the_item_and_the_field(
    client, db, restaurant, staff
):
    """⚠️ ONE READABLE SENTENCE, NOT PYDANTIC'S DUMP. Forty dishes with one bad
    price otherwise produce a wall of nested detail nobody reads."""
    response = await client.post(
        _url(restaurant.id), json=[NAAN, BIRYANI, {**NAAN, "price": -5}]
    )

    assert response.status_code == 422
    assert "item 3" in response.json()["detail"]


async def test_an_unusable_spice_is_refused_rather_than_dropped(
    client, db, restaurant, staff
):
    """`spice` is read by the cart, the composer and the taste mapper. A
    "very hot" that silently became null would drop the dish out of every
    spice-aware path with nothing to show for it."""
    response = await client.post(
        _url(restaurant.id), json=[{**BIRYANI, "spice": "very hot"}]
    )

    assert response.status_code == 422
    assert "spice" in response.json()["detail"]


async def test_nothing_lands_when_any_item_is_bad(client, db, restaurant, staff):
    """One transaction. A half-imported menu is worse than none, because the
    operator cannot tell which half."""
    await client.post(
        _url(restaurant.id), json=[BIRYANI, NAAN, {"name": "Broken"}]
    )

    assert await _items(db, restaurant.id) == []


async def test_an_unknown_field_is_refused(client, restaurant, staff):
    """⚠️ `extra="forbid"`, SO A TYPO IS AN ERROR RATHER THAN A SILENT DROP.
    `"pirce": 380` would otherwise import a free dish."""
    response = await client.post(
        _url(restaurant.id), json=[{**BIRYANI, "pirce": 380}]
    )

    assert response.status_code == 422


# ------------------------------------------------------------------ categories


async def test_categories_are_matched_case_insensitively(
    client, db, restaurant, staff
):
    """The rule `MenuImporter._categories` already follows: a second import of
    one menu adds dishes to "Biryani" rather than creating "biryani" beside it."""
    await client.post(_url(restaurant.id), json=[BIRYANI])
    await client.post(
        _url(restaurant.id),
        json=[{**BIRYANI, "name": "Mutton Biryani", "category": "biryani"}],
    )

    categories = (
        (
            await db.execute(
                select(MenuCategory).where(
                    MenuCategory.restaurant_id == restaurant.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert [c.title for c in categories] == ["Biryani"]


async def test_both_json_shapes_are_accepted(client, restaurant, staff):
    """A bare array and `{"items": [...]}` are both what people paste."""
    first = await client.post(_url(restaurant.id), json=[BIRYANI])
    second = await client.post(_url(restaurant.id), json={"items": [NAAN]})

    assert first.json()["added"] == 1
    assert second.json()["added"] == 1


# --------------------------------------------------------------------- audit


async def test_a_staff_import_is_audited(client, db, restaurant, staff):
    """Filling somebody's menu is a change worth attributing."""
    from app.models import AdminAuditEvent

    await client.post(_url(restaurant.id), json=[BIRYANI])

    rows = (
        (
            await db.execute(
                select(AdminAuditEvent).where(
                    AdminAuditEvent.action == "menu.json_imported"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].detail["added"] == 1
