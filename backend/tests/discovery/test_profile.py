"""Public kitchen pages keep menu prices accurate and tenant data isolated."""

from datetime import time

import pytest
from fastapi import HTTPException

from app.api.discovery import restaurant_profile
from app.models.menu import MenuCategory
from app.models.menu_option import MenuOption, MenuOptionGroup
from tests.discovery.conftest import add_item, add_restaurant


async def test_profile_groups_available_menu_and_preserves_prices(db):
    kitchen = await add_restaurant(db, "kitchen", "Kitchen", tags=["biryani"], is_demo=True)
    first = await add_item(db, kitchen, "First", price_paise=12550, popular=False)
    second = await add_item(db, kitchen, "Second", price_paise=29900, popular=True)
    await add_item(db, kitchen, "Hidden", available=False)
    first_category = await db.get(MenuCategory, first.category_id)
    first_category.sort_order = -1
    second.category_id = first.category_id
    first.sort_order = 0
    second.sort_order = 1
    kitchen.cover_image_url = "https://example.test/cover.jpg"
    kitchen.gallery_image_urls = ["https://example.test/room.jpg"]
    kitchen.pickup_address = "12 Kitchen Road"
    kitchen.city = "Hyderabad"
    await db.commit()

    result = await restaurant_profile(db, kitchen.slug)

    assert len(result.categories) == 1
    assert [(dish.name, dish.price_paise) for dish in result.categories[0].dishes] == [("First", 12550), ("Second", 29900)]
    assert result.categories[0].dishes[1].popular is True
    assert result.address == "12 Kitchen Road"
    assert result.city == "Hyderabad"
    assert result.tags == ["biryani"]
    assert result.is_demo is True
    assert result.cover_image_url == "https://example.test/cover.jpg"
    assert result.gallery_image_urls == ["https://example.test/room.jpg"]


async def test_profile_does_not_leak_private_identity_or_other_tenants(db):
    kitchen = await add_restaurant(db, "one", "One")
    other = await add_restaurant(db, "two", "Two")
    kitchen.owner_phone = "919000000099"
    kitchen.business_pan = "ABCDE1234F"
    kitchen.registered_address = "Private registration address"
    dish = await add_item(db, kitchen, "My dish")
    foreign = await add_item(db, other, "Other dish")
    # Even a malformed cross-tenant category must not leak the foreign dish.
    foreign.category_id = dish.category_id
    group = MenuOptionGroup(restaurant_id=kitchen.id, menu_item_id=dish.id, title="Size", min_select=1, max_select=1)
    db.add(group)
    await db.flush()
    db.add_all([
        MenuOption(restaurant_id=kitchen.id, group_id=group.id, name="Small", price_delta_paise=-3050, sort_order=0),
        MenuOption(restaurant_id=kitchen.id, group_id=group.id, name="Large", price_delta_paise=4000, available=False, sort_order=1),
        MenuOption(restaurant_id=other.id, group_id=group.id, name="Private option", price_delta_paise=9900),
        MenuOptionGroup(restaurant_id=other.id, menu_item_id=dish.id, title="Foreign group"),
    ])
    await db.commit()

    result = await restaurant_profile(db, kitchen.slug)
    assert set(result.model_dump()) == {
        "slug", "name", "cuisine", "locality", "area", "address", "city",
        "latitude", "longitude", "cover_image_url", "gallery_image_urls", "tags",
        "whatsapp_phone", "is_demo", "hours", "opens_at", "closes_at", "timezone",
        "open_now", "accepts_orders", "prep_time_minutes", "categories",
    }
    assert result.address is None
    assert [dish.name for category in result.categories for dish in category.dishes] == ["My dish"]
    groups = result.categories[0].dishes[0].option_groups
    assert len(groups) == 1
    assert groups[0].min_select == 1
    assert [(option.name, option.price_delta_paise, option.available) for option in groups[0].options] == [("Small", -3050, True), ("Large", 4000, False)]


async def test_profile_empty_menu_missing_location_and_paused_orders(db):
    kitchen = await add_restaurant(db, "empty", "Empty", accepts_orders=False)
    result = await restaurant_profile(db, kitchen.slug)
    assert result.categories == []
    assert result.cover_image_url is None
    assert result.latitude is None and result.longitude is None
    assert result.open_now is None
    assert result.accepts_orders is False


async def test_profile_cover_fallback_uses_available_dish_not_gallery(db):
    kitchen = await add_restaurant(db, "photos", "Photos", opens_at=time(17), closes_at=time(1))
    kitchen.gallery_image_urls = ["https://example.test/gallery.jpg"]
    await add_item(db, kitchen, "Hidden", image_url="https://example.test/hidden.jpg", available=False)
    await add_item(db, kitchen, "Visible", image_url="https://example.test/dish.jpg")
    result = await restaurant_profile(db, kitchen.slug)
    assert result.cover_image_url == "https://example.test/dish.jpg"
    assert result.opens_at == "17:00" and result.closes_at == "01:00"
    assert result.open_now in (True, False)


@pytest.mark.parametrize("slug", ["unknown", "x" * 65])
async def test_unknown_profile_is_404(db, slug):
    with pytest.raises(HTTPException) as exc:
        await restaurant_profile(db, slug)
    assert exc.value.status_code == 404
