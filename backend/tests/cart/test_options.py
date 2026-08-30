"""Add-ons, and the rule that a diner's phone never names a price.

WHY THIS FILE CARRIES MORE WEIGHT THAN ITS SIZE SUGGESTS. Options are the first
thing in this system that can change what a cart line costs, and they arrive
from a device the restaurant does not control. `app/models/cart.py` states the
property they had to be built without breaking — `unit_price_paise` is "always
written from `menu_items.price_paise` and never from a caller, which is why no
command object in `app.cart.commands` carries a price field at all: an invented
price is unrepresentable rather than merely rejected" — and README §5 records
deterministic pricing as a commitment in the App Review submission rather than a
preference.

So the wire carries option **ids** and the server does the arithmetic. Most of
what follows is one question asked several ways: can a client make this cart
cost something the restaurant did not set? Each refusal below closes a way it
could.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.errors import InvalidOptions
from app.cart.options import (
    default_selection,
    groups_for,
    needs_customization,
    parse_selection,
    price_options,
    selection_for,
)
from app.cart.service import CartService, variant_key_for
from app.models.cart import CartItem
from app.models.menu_option import MenuOption, MenuOptionGroup

DINER = "919876543210"


async def _group(
    db, restaurant, item, title, *, min_select=0, max_select=1, options=()
):
    """A group and its options. `options` are `(name, delta, **kwargs)` tuples."""
    group = MenuOptionGroup(
        restaurant_id=restaurant.id,
        menu_item_id=item.id,
        title=title,
        min_select=min_select,
        max_select=max_select,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)

    for order, spec in enumerate(options):
        name, delta = spec[0], spec[1]
        extra = spec[2] if len(spec) > 2 else {}
        db.add(
            MenuOption(
                restaurant_id=restaurant.id,
                group_id=group.id,
                name=name,
                price_delta_paise=delta,
                sort_order=order,
                **extra,
            )
        )
    await db.commit()

    # Re-read through `groups_for`, which eager-loads. Touching `group.options`
    # on the freshly committed object would lazy-load inside async and raise
    # MissingGreenlet — the same trap `CartService.add_item` documents around
    # its savepoint.
    return next(g for g in await groups_for(db, item.id) if g.id == group.id)


async def _sauces(db, restaurant, item):
    """The example from the request: a burrito with priced extras."""
    return await _group(
        db, restaurant, item, "Sauces",
        min_select=0, max_select=3,
        options=(("Peri peri", 4000), ("Garlic", 2000), ("Chipotle", 0)),
    )


# --------------------------------------------------------- the canonical form


@pytest.mark.parametrize(
    "ids,expected",
    [
        ([3], "3"),
        ([9, 3], "3+9"),          # sorted, so tap order is not a new cart line
        ([3, 3, 9], "3+9"),       # de-duplicated
        ([], ""),
    ],
)
def test_a_selection_is_stored_in_one_canonical_form(ids, expected):
    assert selection_for(ids) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("3", [3]),
        ("3+9", [3, 9]),
        ("", []),
        (None, []),
        ("nonsense", []),         # arrives from a client; unreadable is "unmade"
        ("3++9", [3, 9]),
        ("3+../etc", [3]),
    ],
)
def test_a_stored_selection_is_parsed_defensively(raw, expected):
    assert parse_selection(raw) == expected


# ------------------------------------------------------------------- pricing


async def test_a_dish_with_no_options_prices_at_zero(db, restaurant, menu):
    priced = await price_options(db, menu["butter_naan"].id, None)

    assert priced.options_paise == 0
    assert priced.snapshot == []


async def test_the_server_prices_the_ids_the_client_sent(db, restaurant, menu):
    """THE WHOLE COMPLIANCE STORY IN ONE TEST.

    The client names two sauces. It does not, and cannot, name ₹60 — that
    number is read out of `menu_options.price_delta_paise` here.
    """
    item = menu["chicken_biryani"]
    sauces = await _sauces(db, restaurant, item)
    peri, garlic, _ = sauces.options

    priced = await price_options(
        db, item.id, {str(sauces.id): selection_for([peri.id, garlic.id])}
    )

    assert priced.options_paise == 6000
    assert [row["name"] for row in priced.snapshot] == ["Peri peri", "Garlic"]
    assert priced.snapshot[0] == {
        "group": "Sauces", "name": "Peri peri", "price_paise": 4000,
    }


async def test_an_option_from_another_dish_is_refused_not_ignored(
    db, restaurant, menu
):
    """Ignoring it would silently serve a different order than the one priced."""
    theirs = await _sauces(db, restaurant, menu["paneer_tikka"])
    mine = await _sauces(db, restaurant, menu["chicken_biryani"])

    with pytest.raises(InvalidOptions):
        await price_options(
            db,
            menu["chicken_biryani"].id,
            {str(theirs.id): str(theirs.options[0].id)},
        )
    # And naming MY group with THEIR option id is refused too.
    with pytest.raises(InvalidOptions):
        await price_options(
            db,
            menu["chicken_biryani"].id,
            {str(mine.id): str(theirs.options[0].id)},
        )


async def test_an_option_from_another_restaurant_prices_nothing(
    db, restaurant, other_restaurant, menu, other_menu
):
    """THE TENANCY TEST. Option ids are guessable integers."""
    theirs = await _sauces(db, other_restaurant, other_menu["chicken_biryani"])
    mine = await _sauces(db, restaurant, menu["chicken_biryani"])

    with pytest.raises(InvalidOptions):
        await price_options(
            db,
            menu["chicken_biryani"].id,
            {str(mine.id): str(theirs.options[0].id)},
        )


async def test_a_sold_out_option_is_refused(db, restaurant, menu):
    item = menu["chicken_biryani"]
    group = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000, {"available": False}),),
    )

    with pytest.raises(InvalidOptions) as caught:
        await price_options(db, item.id, {str(group.id): str(group.options[0].id)})

    assert "Peri peri" in str(caught.value)


async def test_a_required_group_left_empty_is_refused(db, restaurant, menu):
    item = menu["chicken_biryani"]
    group = await _group(
        db, restaurant, item, "Size", min_select=1, max_select=1,
        options=(("Regular", 0), ("Large", 6000)),
    )

    with pytest.raises(InvalidOptions) as caught:
        await price_options(db, item.id, {})

    # Names the group — "that isn't valid" is useless on a dish asking three
    # questions.
    assert "Size" in str(caught.value)


async def test_more_selections_than_the_group_allows_is_refused(
    db, restaurant, menu
):
    item = menu["chicken_biryani"]
    group = await _group(
        db, restaurant, item, "Sauces", max_select=1,
        options=(("Peri peri", 4000), ("Garlic", 2000)),
    )
    both = selection_for([o.id for o in group.options])

    with pytest.raises(InvalidOptions):
        await price_options(db, item.id, {str(group.id): both})


async def test_a_group_key_the_dish_does_not_have_is_refused(db, restaurant, menu):
    with pytest.raises(InvalidOptions):
        await price_options(db, menu["chicken_biryani"].id, {"99999": "1"})


async def test_the_legacy_spice_key_still_passes_through(db, restaurant, menu):
    """`{"spice": "hot"}` is written by the reply-button picker, the catalog
    intake and the stdlib demo agent — which README §5/§6 freeze. It carries no
    price and must not be read as a group id."""
    priced = await price_options(
        db, menu["chicken_biryani"].id, {"spice": "hot"}
    )

    assert priced.options_paise == 0
    assert priced.snapshot == []


async def test_a_negative_total_is_floored_at_zero(db, restaurant, menu):
    """Deltas are signed so "small, −₹30" is expressible. Nobody is paid to eat."""
    item = menu["butter_naan"]
    group = await _group(
        db, restaurant, item, "Size", options=(("Half", -999_00),),
    )

    priced = await price_options(
        db, item.id, {str(group.id): str(group.options[0].id)}
    )

    assert priced.options_paise == 0


# ------------------------------------------------------- have we asked yet?


async def test_an_unanswered_required_group_is_reported(db, restaurant, menu):
    """REPLACES "IS `customizations` EMPTY?".

    That proxy — used by the catalog intake — cannot tell a diner who was asked
    and declined from one who was never asked at all.
    """
    item = menu["chicken_biryani"]
    size = await _group(
        db, restaurant, item, "Size", min_select=1, options=(("Regular", 0),),
    )

    pending = await needs_customization(db, item.id, {})
    assert pending is not None and pending.id == size.id

    answered = await needs_customization(
        db, item.id, {str(size.id): str(size.options[0].id)}
    )
    assert answered is None


async def test_declining_an_optional_group_is_not_pending_work(
    db, restaurant, menu
):
    item = menu["chicken_biryani"]
    await _sauces(db, restaurant, item)

    # Empty, and correctly so — an optional group needs no answer.
    assert await needs_customization(db, item.id, {}) is None


async def test_add_as_is_means_the_defaults_and_nothing_else(db, restaurant, menu):
    item = menu["chicken_biryani"]
    group = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000, {"is_default": True}), ("Garlic", 2000)),
    )

    chosen = default_selection(await groups_for(db, item.id))

    assert chosen == {str(group.id): str(group.options[0].id)}


# ------------------------------------------------- through the cart service


async def test_the_cart_line_carries_the_price_and_the_snapshot(
    db, restaurant, menu
):
    item = menu["chicken_biryani"]
    sauces = await _sauces(db, restaurant, item)
    peri = sauces.options[0]

    line = await CartService(db).add_item(
        restaurant.id, DINER, item.id, 1,
        {str(sauces.id): str(peri.id)},
    )

    assert line.unit_price_paise == item.price_paise   # still the menu price
    assert line.options_paise == 4000                  # and the add-on, apart
    assert line.line_total_paise == item.price_paise + 4000
    assert line.options[0]["name"] == "Peri peri"


async def test_the_bill_includes_the_add_ons(db, restaurant, menu):
    """A total that forgets an add-on is the worst kind of pricing bug: the
    diner is shown one number and charged another."""
    item = menu["chicken_biryani"]
    sauces = await _sauces(db, restaurant, item)

    carts = CartService(db)
    await carts.add_item(
        restaurant.id, DINER, item.id, 2, {str(sauces.id): str(sauces.options[0].id)}
    )
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)

    assert totals.subtotal_paise == (item.price_paise + 4000) * 2


async def test_two_different_option_sets_are_two_lines(db, restaurant, menu):
    item = menu["chicken_biryani"]
    sauces = await _sauces(db, restaurant, item)
    peri, garlic, _ = sauces.options
    carts = CartService(db)

    await carts.add_item(restaurant.id, DINER, item.id, 1, {str(sauces.id): str(peri.id)})
    await carts.add_item(restaurant.id, DINER, item.id, 1, {str(sauces.id): str(garlic.id)})

    lines = (await db.execute(select(CartItem))).scalars().all()
    assert len(lines) == 2


async def test_the_same_options_in_a_different_order_fold_into_one_line(
    db, restaurant, menu
):
    item = menu["chicken_biryani"]
    sauces = await _sauces(db, restaurant, item)
    peri, garlic, _ = sauces.options
    carts = CartService(db)

    await carts.add_item(
        restaurant.id, DINER, item.id, 1,
        {str(sauces.id): selection_for([peri.id, garlic.id])},
    )
    await carts.add_item(
        restaurant.id, DINER, item.id, 1,
        {str(sauces.id): selection_for([garlic.id, peri.id])},
    )

    lines = (await db.execute(select(CartItem))).scalars().all()
    assert len(lines) == 1
    assert lines[0].quantity == 2


async def test_a_refused_selection_adds_nothing(db, restaurant, menu):
    item = menu["chicken_biryani"]
    await _group(
        db, restaurant, item, "Size", min_select=1, options=(("Regular", 0),),
    )

    with pytest.raises(InvalidOptions):
        await CartService(db).add_item(restaurant.id, DINER, item.id, 1, {})

    assert (await db.execute(select(CartItem))).scalars().all() == []


def test_the_widened_variant_key_holds_a_full_dish():
    """Six groups of ten options each — the documented ceiling, at nine-digit ids.

    THIS TEST ALREADY EARNED ITS PLACE. The column was first widened to 400,
    which looked generous next to the old 200 and is 259 characters short of
    what a legal selection can produce. Overflowing would not raise — `String`
    truncates — and two different orders would have folded into one cart line.
    """
    from app.models.cart import MAX_VARIANT_KEY
    from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS

    biggest = 999_999_999
    worst = {
        str(biggest - g): selection_for(
            [biggest - (g * MAX_OPTIONS + o) for o in range(MAX_OPTIONS)]
        )
        for g in range(MAX_GROUPS)
    }

    assert len(variant_key_for(worst)) <= MAX_VARIANT_KEY


def test_the_cart_service_still_accepts_no_price_from_anyone():
    """The invariant this whole design was shaped by, asserted directly.

    If a `price` parameter ever appears on a cart write, an invented price has
    become representable — and `app/models/cart.py` says it must not be.
    """
    import inspect

    for name in ("add_item", "update_item_quantity", "remove_item"):
        params = inspect.signature(getattr(CartService, name)).parameters
        assert not any("price" in p for p in params), name
