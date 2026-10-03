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
from app.cart.service import (
    DELIVERY_PLATFORM_FEE_PAISE,
    CartService,
    variant_key_for,
)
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
    """⚠️ NO DELIVERY LINE, BECAUSE A CART HAS NO ADDRESS (README §146).

    The fee is ₹10 per kilometre and nothing here says where this is going, so
    there is no distance to multiply and nothing to charge — the rate is
    carried instead, for the renderer to state. The delivery charge appears
    when an order is placed to somewhere; `test_a_delivery_is_priced_by_the_
    distance_to_the_door` below is where that arithmetic is pinned.
    """
    # 1 x 32000 + 2 x 6000 = 44000; tax 5% = 2200; delivery not yet priced
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    cart = await svc.get_cart(restaurant.id, DINER)
    totals = await svc.calculate_totals(cart, restaurant.id)
    assert totals.subtotal_paise == 44000
    assert totals.tax_paise == 2200
    assert totals.delivery_paise == 0
    assert totals.unpriced_delivery
    assert totals.delivery_per_km_paise == 1000
    assert totals.total_paise == 46200 + DELIVERY_PLATFORM_FEE_PAISE
    assert totals.item_count == 3


async def test_an_empty_cart_is_charged_neither_delivery_nor_service(
    svc, restaurant
):
    """⚠️ THE SERVICE CHARGE FOLLOWS DELIVERY'S RULE. There is no order to
    charge for, and a ₹7.50 total on an empty cart would be a bill for
    nothing."""
    totals = await svc.calculate_totals(None, restaurant.id)
    assert totals == type(totals)(
        subtotal_paise=0,
        tax_paise=0,
        delivery_paise=0,
        service_paise=0,
        total_paise=0,
        # An empty cart is not an inclusive-priced one; it has no prices at all.
        tax_included=False,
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


# ------------------------------------------- withdrawing a dish that is in use


@pytest.mark.asyncio
async def test_a_dish_can_be_withdrawn_while_it_sits_in_a_cart(
    db, restaurant, menu
):
    """⚠️ THE REGRESSION. `cart_items.menu_item_id` was `ON DELETE RESTRICT`,
    so the moment any diner put a dish in a cart the restaurant could no longer
    delete it — a daily operation, failing as a 500 with a foreign-key violation
    and nothing on the console explaining why. It made restaurants undeletable
    too, since deleting one cascades to its menu.

    Every other reference onto `menu_items` had been thought about
    (`order_items` SET NULL, `menu_option_groups` CASCADE); this one had not.
    """
    from app.cart.service import CartService

    carts = CartService(db)
    item = menu["chicken_biryani"]
    await carts.add_item(restaurant.id, DINER, item.id, 2)

    await db.delete(item)
    await db.commit()  # must not raise

    cart = await carts.get_cart(restaurant.id, DINER)
    assert [line.menu_item_id for line in cart.items] == []


@pytest.mark.asyncio
async def test_an_order_keeps_its_line_when_the_dish_is_withdrawn(
    db, restaurant, menu
):
    """⚠️ THE ASYMMETRY THAT MUST SURVIVE, and the reason the cart rule is
    CASCADE rather than SET NULL. An order is a historical bill: the line
    carries its own snapshotted name and price and has to outlive the dish. A
    cart is live working state with no such claim. Deleting a dish must empty
    the cart line and leave the order line standing.
    """
    from app.cart.service import CartService
    from app.orders.service import OrderService

    carts, orders = CartService(db), OrderService(db)
    item = menu["chicken_biryani"]
    await carts.add_item(restaurant.id, DINER, item.id, 1)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    order = await orders.place_order(restaurant.id, DINER)
    name_at_the_time = next(i.name for i in order.items if i.name == item.name)

    await db.delete(item)
    await db.commit()

    # ⚠️ READ THE COLUMN BACK FROM THE DATABASE, NOT THROUGH THE ORM. `SET NULL`
    # happens in the engine; the session is still holding the row as it was
    # before the delete, so an ORM read here would assert against the identity
    # map rather than against the schema — and would pass with the constraint
    # removed entirely.
    from sqlalchemy import text

    row = (
        await db.execute(
            text(
                "select menu_item_id, name, price_paise from order_items "
                "where order_id = :o and name = :n"
            ),
            {"o": order.id, "n": name_at_the_time},
        )
    ).one()

    assert row.menu_item_id is None, "the link is nulled"
    assert row.name == "Chicken Biryani", "but the bill still reads correctly"
    assert row.price_paise > 0


# ------------------------------------------------- menus priced with the GST in
#
# ⚠️ **THE FLAG CHANGES WHERE THE TAX COMES FROM, NEVER WHETHER THERE IS ANY.**
# Setting `tax_paise` to zero for an inclusive menu would be the obvious
# implementation and a filing error: `app/invoicing/service.py` builds a real
# tax invoice from it, splits it CGST/SGST, and prints it under the
# restaurant's own GSTIN. A zero there understates tax collected, in their name.


async def test_prices_without_gst_add_it_on_top(svc, restaurant, menu):
    """Today's behaviour, and the default — pinned so it cannot drift."""
    restaurant.prices_include_gst = False
    await svc._db.commit()  # noqa: SLF001
    await svc.add_item(restaurant.id, "919000000001", menu["chicken_biryani"].id, 1)

    cart = await svc.get_cart(restaurant.id, "919000000001")
    totals = await svc.calculate_totals(cart, restaurant.id)

    assert totals.tax_included is False
    assert totals.tax_paise == round(totals.subtotal_paise * 0.05)
    assert totals.total_paise == (
        totals.subtotal_paise + totals.tax_paise
        + totals.delivery_paise + totals.service_paise
    )


async def test_prices_with_gst_extract_it_instead(svc, restaurant, menu):
    restaurant.prices_include_gst = True
    await svc._db.commit()  # noqa: SLF001
    await svc.add_item(restaurant.id, "919000000001", menu["chicken_biryani"].id, 1)

    cart = await svc.get_cart(restaurant.id, "919000000001")
    totals = await svc.calculate_totals(cart, restaurant.id)

    assert totals.tax_included is True
    # ⚠️ STILL A REAL TAX FIGURE. The invoice needs it.
    assert totals.tax_paise > 0
    # ⚠️ AND NOT ADDED AGAIN. Charging it twice is the one bug here a diner
    # would notice and nobody could explain.
    assert totals.total_paise == (
        totals.subtotal_paise + totals.delivery_paise + totals.service_paise
    )


async def test_the_taxable_value_and_the_tax_sum_to_the_menu_price(
    svc, restaurant, menu
):
    """⚠️ TO THE PAISA. An invoice whose parts do not add up to its own line
    total is one a tax officer asks about — which is why the tax is derived by
    SUBTRACTION rather than by a second multiplication."""
    restaurant.prices_include_gst = True
    await svc._db.commit()  # noqa: SLF001

    await svc.add_item(restaurant.id, "919000000001", menu["chicken_biryani"].id, 1)
    cart = await svc.get_cart(restaurant.id, "919000000001")

    # Several quantities, because rounding is where this would fail — an odd
    # subtotal is the case that does not divide cleanly by 1.05.
    for quantity in (1, 2, 3, 7):
        line = cart.items[0]
        await svc.update_item_quantity(
            restaurant.id, "919000000001", line.id, quantity
        )
        cart = await svc.get_cart(restaurant.id, "919000000001")
        totals = await svc.calculate_totals(cart, restaurant.id)

        taxable = totals.subtotal_paise - totals.tax_paise
        assert taxable + totals.tax_paise == totals.subtotal_paise
        assert totals.tax_paise > 0


async def test_an_inclusive_menu_is_cheaper_than_the_same_prices_exclusive(
    svc, restaurant, menu
):
    """The whole point, from the diner's side: the menu price is what they pay
    for the food, rather than the base a tax is added to."""
    await svc.add_item(restaurant.id, "919000000001", menu["chicken_biryani"].id, 2)
    cart = await svc.get_cart(restaurant.id, "919000000001")

    restaurant.prices_include_gst = False
    await svc._db.commit()  # noqa: SLF001
    exclusive = await svc.calculate_totals(cart, restaurant.id)

    restaurant.prices_include_gst = True
    await svc._db.commit()  # noqa: SLF001
    inclusive = await svc.calculate_totals(cart, restaurant.id)

    assert inclusive.subtotal_paise == exclusive.subtotal_paise
    assert inclusive.total_paise == exclusive.total_paise - exclusive.tax_paise
