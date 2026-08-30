"""Editing a dish's customization groups through the console API.

TWO GAPS CLOSED AT ONCE. `POST`/`PATCH /api/menu/items` had no tests at all
before this file — the console's only write path to the menu, unexercised — and
option groups are the first nested structure either route has ever accepted.
Everything else on a menu item is a scalar that rides `**body.model_dump()`;
groups are rows, so they need their own handling and their own proof.

The rule the API half enforces, which `app/cart/options.py` then relies on: a
group's shape must be satisfiable. A required group with no options, or a
`min_select` above the number of options, would be a dish nobody could ever
order — refused at 422 where a person is typing, rather than discovered at
dinner time.
"""

from __future__ import annotations

import pytest

from app.models import UserRole

BURRITO = {
    "name": "Peri Peri Chicken Burrito",
    "price_paise": 32000,
    "veg": False,
}


@pytest.fixture
async def kitchen(client, db, restaurant, make_user, sign_in):
    """A signed-in owner and a section to put dishes in."""
    from app.models.menu import MenuCategory

    category = MenuCategory(restaurant_id=restaurant.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)

    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    return category


def _group(title, options, **kwargs):
    return {"title": title, "options": options, **kwargs}


async def test_a_dish_round_trips_its_groups(client, kitchen):
    """The example from the request, end to end through the API."""
    response = await client.post(
        "/api/menu/items",
        json={
            **BURRITO,
            "category_id": kitchen.id,
            "option_groups": [
                _group(
                    "Spice level",
                    [{"name": "Mild"}, {"name": "Hot", "is_default": True}],
                    min_select=1,
                    max_select=1,
                ),
                _group(
                    "Extra fillings",
                    [
                        {"name": "Cheese", "price_delta_paise": 4000},
                        {"name": "Guacamole", "price_delta_paise": 6000},
                    ],
                    max_select=2,
                ),
            ],
        },
    )

    assert response.status_code == 201
    groups = response.json()["option_groups"]
    assert [g["title"] for g in groups] == ["Spice level", "Extra fillings"]
    # Payload order is preserved as `sort_order`, so the console, the Flow and
    # the button fallback all ask the questions in the order the restaurant
    # arranged them.
    assert [g["sort_order"] for g in groups] == [0, 1]
    assert groups[0]["min_select"] == 1  # required
    assert groups[1]["options"][0]["price_delta_paise"] == 4000
    # Ids are assigned by us and are what a diner's client will send back.
    assert all(o["id"] for g in groups for o in g["options"])


async def test_the_menu_listing_carries_the_groups(client, kitchen):
    """`GET /api/menu` is what the console loads. A lazy load here would be a
    MissingGreenlet at serialisation time, far from the code that caused it."""
    await client.post(
        "/api/menu/items",
        json={
            **BURRITO,
            "category_id": kitchen.id,
            "option_groups": [_group("Sauces", [{"name": "Peri peri"}])],
        },
    )

    listing = (await client.get("/api/menu")).json()

    item = listing[0]["items"][0]
    assert item["option_groups"][0]["options"][0]["name"] == "Peri peri"


async def test_a_patch_replaces_the_groups_wholesale(client, kitchen):
    """The console holds the whole list locally and sends it back on save."""
    created = (
        await client.post(
            "/api/menu/items",
            json={
                **BURRITO,
                "category_id": kitchen.id,
                "option_groups": [_group("Sauces", [{"name": "Peri peri"}])],
            },
        )
    ).json()

    updated = (
        await client.patch(
            f"/api/menu/items/{created['id']}",
            json={"option_groups": [_group("Size", [{"name": "Regular"}])]},
        )
    ).json()

    assert [g["title"] for g in updated["option_groups"]] == ["Size"]


async def test_omitting_the_field_leaves_the_groups_alone(client, kitchen):
    """PATCH semantics: unset means "don't touch", which is how the availability
    toggle can send one field without wiping a dish's customizations."""
    created = (
        await client.post(
            "/api/menu/items",
            json={
                **BURRITO,
                "category_id": kitchen.id,
                "option_groups": [_group("Sauces", [{"name": "Peri peri"}])],
            },
        )
    ).json()

    updated = (
        await client.patch(
            f"/api/menu/items/{created['id']}", json={"available": False}
        )
    ).json()

    assert updated["available"] is False
    assert [g["title"] for g in updated["option_groups"]] == ["Sauces"]


async def test_an_empty_list_clears_them(client, kitchen):
    created = (
        await client.post(
            "/api/menu/items",
            json={
                **BURRITO,
                "category_id": kitchen.id,
                "option_groups": [_group("Sauces", [{"name": "Peri peri"}])],
            },
        )
    ).json()

    updated = (
        await client.patch(
            f"/api/menu/items/{created['id']}", json={"option_groups": []}
        )
    ).json()

    assert updated["option_groups"] == []


# ------------------------------------------------------------ what is refused


@pytest.mark.parametrize(
    "group,why",
    [
        ({"title": "Sauces", "options": []}, "a group nobody can answer"),
        (
            {"title": "Sauces", "options": [{"name": "A"}], "min_select": 2},
            "requires more choices than it offers",
        ),
        (
            {
                "title": "Sauces",
                "options": [{"name": "A"}],
                "min_select": 2,
                "max_select": 1,
            },
            "min above max",
        ),
        (
            {
                "title": "Sauces",
                "options": [{"name": "Peri peri"}, {"name": " PERI PERI "}],
                "max_select": 2,
            },
            "two options a diner cannot tell apart",
        ),
    ],
)
async def test_an_unsatisfiable_group_is_refused(client, kitchen, group, why):
    """Refused where somebody is typing, not discovered at dinner time.

    Each of these would produce a dish that can never be added to a cart,
    because `price_options` would refuse every selection against it.
    """
    response = await client.post(
        "/api/menu/items",
        json={**BURRITO, "category_id": kitchen.id, "option_groups": [group]},
    )

    assert response.status_code == 422, why


async def test_too_many_groups_is_refused(client, kitchen):
    """The cap is a WhatsApp payload cap, not only a sanity one: every group
    travels in the Flow send payload as its own fixed slot."""
    from app.models.menu_option import MAX_GROUPS

    response = await client.post(
        "/api/menu/items",
        json={
            **BURRITO,
            "category_id": kitchen.id,
            "option_groups": [
                _group(f"Group {n}", [{"name": "A"}]) for n in range(MAX_GROUPS + 1)
            ],
        },
    )

    assert response.status_code == 422


async def test_the_payloads_restaurant_id_is_never_believed(client, kitchen, db):
    """Both option tables carry `restaurant_id` so scoping never joins — which
    means a caller who could set it would be choosing who owns a priced add-on.

    The field is not in the schema at all, so this asserts the stronger thing:
    it is unrepresentable, and what lands in the row is the session's tenant.
    """
    from sqlalchemy import select

    from app.models.menu_option import MenuOption, MenuOptionGroup

    await client.post(
        "/api/menu/items",
        json={
            **BURRITO,
            "category_id": kitchen.id,
            "restaurant_id": 999_999,
            "option_groups": [
                {
                    "title": "Sauces",
                    "restaurant_id": 999_999,
                    "options": [{"name": "Peri peri", "restaurant_id": 999_999}],
                }
            ],
        },
    )

    group = (await db.execute(select(MenuOptionGroup))).scalars().one()
    option = (await db.execute(select(MenuOption))).scalars().one()
    assert group.restaurant_id == kitchen.restaurant_id
    assert option.restaurant_id == kitchen.restaurant_id


async def test_another_tenants_item_is_not_editable(
    client, db, restaurant, make_user, sign_in
):
    """404, never 403 — the rule `_get_owned_item` already follows, now with a
    nested payload that would otherwise write rows against a foreign item."""
    from app.models import Restaurant
    from app.models.menu import MenuCategory, MenuItem

    other = Restaurant(slug="other-kitchen", name="Other Kitchen")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    category = MenuCategory(restaurant_id=other.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)
    theirs = MenuItem(
        category_id=category.id,
        restaurant_id=other.id,
        slug="theirs",
        name="Theirs",
        price_paise=100,
    )
    db.add(theirs)
    await db.commit()
    await db.refresh(theirs)

    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    response = await client.patch(
        f"/api/menu/items/{theirs.id}",
        json={"option_groups": [_group("Sauces", [{"name": "Peri peri"}])]},
    )

    assert response.status_code == 404
