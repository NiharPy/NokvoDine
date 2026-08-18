"""CartService invariants.

These are the guarantees the rest of the system is allowed to assume: that a
price can only come from the menu, that a wrong tenant sees nothing, that a
failed command changes nothing, and that the totals shown to a diner are the
ones the database can reproduce.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.errors import (
    CartItemNotFound,
    InvalidQuantity,
    MenuItemNotFound,
    MenuItemUnavailable,
)
from app.cart.service import CartService, variant_key_for
from app.models.cart import Cart, CartItem, CartStatus

from .conftest import DINER, OTHER_DINER


@pytest.fixture
def svc(db):
    return CartService(db)


# ----------------------------------------------------------------- basic adds
async def test_add_creates_cart_and_line(svc, restaurant, menu):
    line = await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    assert line.quantity == 2
    assert line.unit_price_paise == 32000

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart is not None and cart.status is CartStatus.active
    assert len(cart.items) == 1


async def test_adding_same_item_twice_merges_into_one_line(svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 1, "same item and options must be one line"
    assert cart.items[0].quantity == 5


async def test_different_customizations_are_separate_lines(svc, restaurant, menu):
    item = menu["chicken_biryani"].id
    await svc.add_item(restaurant.id, DINER, item, 1, {"spice": "mild"})
    await svc.add_item(restaurant.id, DINER, item, 1, {"spice": "hot"})

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 2, "mild and hot are different things to cook"


def test_variant_key_is_order_independent():
    # Two dicts that differ only in insertion order must produce one line, or
    # the unique constraint silently stops deduplicating.
    assert variant_key_for({"spice": "hot", "size": "full"}) == variant_key_for(
        {"size": "full", "spice": "hot"}
    )
    assert variant_key_for({}) == ""


# ------------------------------------------------------------- price authority
async def test_price_always_comes_from_the_menu_not_the_caller(svc, restaurant, menu):
    """The service exposes no way to supply a price. This proves the value used."""
    line = await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 1)
    assert line.unit_price_paise == menu["mutton_biryani"].price_paise == 38000


async def test_menu_price_change_is_picked_up_on_next_add(svc, db, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    menu["coke"].price_paise = 5000
    await db.commit()

    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].unit_price_paise == 5000, (
        "the diner is being shown a fresh total, so it must use the fresh price"
    )


# ----------------------------------------------------------------- validation
async def test_unknown_menu_item_is_rejected(svc, restaurant):
    with pytest.raises(MenuItemNotFound):
        await svc.add_item(restaurant.id, DINER, 999999, 1)


async def test_unavailable_item_cannot_be_added(svc, db, restaurant, menu):
    menu["coke"].available = False
    await db.commit()
    with pytest.raises(MenuItemUnavailable):
        await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)


@pytest.mark.parametrize("quantity", [0, -1, 100])
async def test_invalid_quantities_are_rejected(svc, restaurant, menu, quantity):
    with pytest.raises(InvalidQuantity):
        await svc.add_item(restaurant.id, DINER, menu["coke"].id, quantity)


async def test_rejected_command_leaves_no_partial_state(svc, db, restaurant, menu):
    with pytest.raises(InvalidQuantity):
        await svc.add_item(restaurant.id, DINER, menu["coke"].id, 0)

    lines = (await db.execute(select(CartItem))).scalars().all()
    carts = (await db.execute(select(Cart))).scalars().all()
    assert lines == [], "a rejected add must not create a line"
    assert carts == [], "a rejected add must not even create a cart"


# ------------------------------------------------------------------- tenancy
async def test_cannot_add_another_restaurants_item(
    svc, restaurant, menu, other_menu
):
    with pytest.raises(MenuItemNotFound):
        await svc.add_item(restaurant.id, DINER, other_menu["chicken_biryani"].id, 1)


async def test_cannot_touch_another_diners_line(svc, restaurant, menu):
    line = await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    with pytest.raises(CartItemNotFound):
        await svc.update_item_quantity(restaurant.id, OTHER_DINER, line.id, 5)
    with pytest.raises(CartItemNotFound):
        await svc.remove_item(restaurant.id, OTHER_DINER, line.id)


async def test_cannot_touch_a_line_across_tenants(
    svc, restaurant, other_restaurant, menu
):
    line = await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    with pytest.raises(CartItemNotFound):
        await svc.update_item_quantity(other_restaurant.id, DINER, line.id, 5)


async def test_two_diners_have_independent_carts(svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    await svc.add_item(restaurant.id, OTHER_DINER, menu["butter_naan"].id, 3)

    mine = await svc.get_cart(restaurant.id, DINER)
    theirs = await svc.get_cart(restaurant.id, OTHER_DINER)
    assert len(mine.items) == 1 and mine.items[0].quantity == 1
    assert len(theirs.items) == 1 and theirs.items[0].quantity == 3


# -------------------------------------------------------------- update/remove
async def test_update_quantity(svc, restaurant, menu):
    line = await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    updated = await svc.update_item_quantity(restaurant.id, DINER, line.id, 1)
    assert updated.quantity == 1


async def test_update_to_zero_is_refused_not_treated_as_removal(svc, restaurant, menu):
    line = await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    with pytest.raises(InvalidQuantity):
        await svc.update_item_quantity(restaurant.id, DINER, line.id, 0)

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 3, "the refused update must not have applied"


async def test_remove_deletes_the_line_and_returns_its_name(svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    naan = await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    name = await svc.remove_item(restaurant.id, DINER, naan.id)
    assert name == "Butter Naan"

    cart = await svc.get_cart(restaurant.id, DINER)
    assert [i.menu_item_id for i in cart.items] == [menu["chicken_biryani"].id]


async def test_remove_unknown_line_is_rejected(svc, restaurant, menu):
    with pytest.raises(CartItemNotFound):
        await svc.remove_item(restaurant.id, DINER, 999999)


async def test_clear_empties_the_cart_but_keeps_it(svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 2)

    removed = await svc.clear_cart(restaurant.id, DINER)
    assert removed == 2

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart is not None and cart.items == []


async def test_clear_on_empty_cart_is_a_no_op(svc, restaurant):
    assert await svc.clear_cart(restaurant.id, DINER) == 0


# --------------------------------------------------------------------- totals
async def test_totals_match_the_agents_arithmetic(svc, restaurant, menu):
    # 1 x 32000 + 2 x 6000 = 44000; tax 5% = 2200; delivery 3900
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    cart = await svc.get_cart(restaurant.id, DINER)
    totals = await svc.calculate_totals(cart, restaurant.id)
    assert totals.subtotal_paise == 44000
    assert totals.tax_paise == 2200
    assert totals.delivery_paise == 3900
    assert totals.total_paise == 50100
    assert totals.item_count == 3


async def test_empty_cart_is_charged_no_delivery_fee(svc, restaurant):
    totals = await svc.calculate_totals(None, restaurant.id)
    assert totals == type(totals)(
        subtotal_paise=0,
        tax_paise=0,
        delivery_paise=0,
        total_paise=0,
        item_count=0,
        meets_minimum=False,
        minimum_paise=20000,
    )


async def test_totals_are_integers_never_floats(svc, restaurant, menu):
    # 3 x 32000 = 96000, 5% = 4800 exactly; the interesting part is the type.
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    cart = await svc.get_cart(restaurant.id, DINER)
    totals = await svc.calculate_totals(cart, restaurant.id)
    for value in (
        totals.subtotal_paise,
        totals.tax_paise,
        totals.delivery_paise,
        totals.total_paise,
    ):
        assert isinstance(value, int) and not isinstance(value, bool)


async def test_tax_rounds_half_up_on_an_odd_subtotal(svc, db, restaurant, menu):
    """A subtotal whose 5% is fractional. Half-up, and computed once."""
    menu["coke"].price_paise = 4050  # 5% of 4050 = 202.5 -> 203
    await db.commit()
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)

    cart = await svc.get_cart(restaurant.id, DINER)
    totals = await svc.calculate_totals(cart, restaurant.id)
    assert totals.tax_paise == 203


async def test_minimum_order_is_reported_not_enforced(svc, restaurant, menu):
    """Below minimum is a fact for the response layer, not a refusal to add."""
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    cart = await svc.get_cart(restaurant.id, DINER)
    totals = await svc.calculate_totals(cart, restaurant.id)
    assert totals.meets_minimum is False
    assert totals.minimum_paise == 20000


# ----------------------------------------------------------------- lifecycle
async def test_mark_ordered_frees_the_active_slot_for_a_new_cart(svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    first = await svc.get_cart(restaurant.id, DINER)
    await svc.mark_ordered(restaurant.id, DINER)

    assert await svc.get_cart(restaurant.id, DINER) is None
    second = await svc.get_cart(restaurant.id, DINER, create=True)
    assert second.id != first.id, "checkout must not reuse the ordered cart"
    assert second.items == []


async def test_get_cart_without_create_does_not_create(svc, db, restaurant):
    assert await svc.get_cart(restaurant.id, DINER) is None
    assert (await db.execute(select(Cart))).scalars().all() == []
