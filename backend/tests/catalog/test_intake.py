"""Absorbing a catalog cart.

`test_the_claimed_price_is_ignored_entirely` is the most important test in the
package. The `order` payload states its own prices; if those were ever trusted,
a diner could edit one and pay it. Everything else here is about being specific
with a diner rather than vague.
"""

from __future__ import annotations

from app.cart.service import CartService
from app.catalog.intake import (
    AWAIT_CONFIRM,
    AWAIT_OPTIONS,
    CANCEL_ID,
    CONFIRM_ID,
    CatalogOrderIntake,
    OPTION_PREFIX,
    parse_option_button,
)
from app.models.messaging import DinerSession
from sqlalchemy import select

async def make_group(db, restaurant, item, title, *, min_select=0, max_select=1, options=()):
    """A group and its options, eagerly re-read so `.options` is safe to touch."""
    from app.cart.options import groups_for
    from app.models.menu_option import MenuOption, MenuOptionGroup

    group = MenuOptionGroup(
        restaurant_id=restaurant.id, menu_item_id=item.id, title=title,
        min_select=min_select, max_select=max_select,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    for order_, (name, delta) in enumerate(options):
        db.add(MenuOption(
            restaurant_id=restaurant.id, group_id=group.id, name=name,
            price_delta_paise=delta, sort_order=order_,
        ))
    await db.commit()
    return next(g for g in await groups_for(db, item.id) if g.id == group.id)


DINER = "919000000001"
CATALOG = "cat-spice-route"


def order(*lines, catalog_id: str = CATALOG, text: str | None = None) -> dict:
    """Build an `order` payload. `lines` are (retailer_id, qty, claimed_price)."""
    payload = {
        "catalog_id": catalog_id,
        "product_items": [
            {
                "product_retailer_id": slug,
                "quantity": str(qty),
                "item_price": price,
                "currency": "INR",
            }
            for slug, qty, price in lines
        ],
    }
    if text:
        payload["text"] = text
    return payload


async def cart_lines(db, restaurant) -> list[tuple[int, int]]:
    """(menu_item_id, quantity, unit_price_paise) for the active cart."""
    cart = await CartService(db).get_cart(restaurant.id, DINER)
    return [(line.quantity, line.unit_price_paise) for line in (cart.items if cart else [])]


def bodies(outcome) -> str:
    """Everything the diner would read, joined."""
    out = []
    for reply in outcome.replies:
        if reply["type"] == "text":
            out.append(reply["text"]["body"])
        else:
            out.append(reply["interactive"]["body"]["text"])
    return "\n".join(out)


# ------------------------------------------------------------------- pricing


async def test_the_claimed_price_is_ignored_entirely(db, restaurant, make_item, caplog):
    """THE TEST THIS MODULE EXISTS FOR.

    The payload claims ₹1 for a ₹320 dish. The cart must hold ₹320, and the
    discrepancy must be logged — it is the only direct measurement of catalog
    drift there is.
    """
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    with caplog.at_level("WARNING"):
        outcome = await CatalogOrderIntake(db).handle(
            restaurant, DINER, order(("chicken_biryani", 1, "1.00")),
            expected_catalog_id=CATALOG,
        )

    assert outcome.added == ["chicken_biryani"]
    assert await cart_lines(db, restaurant) == [(1, 32000)]
    assert "catalog drift" in caplog.text
    assert "32000" in caplog.text


async def test_a_matching_price_logs_nothing(db, restaurant, make_item, caplog):
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    with caplog.at_level("WARNING"):
        await CatalogOrderIntake(db).handle(
            restaurant, DINER, order(("chicken_biryani", 2, "320.00")),
            expected_catalog_id=CATALOG,
        )
    assert "catalog drift" not in caplog.text
    assert await cart_lines(db, restaurant) == [(2, 32000)]


async def test_a_malformed_price_claim_does_not_cost_the_order(
    db, restaurant, make_item
):
    """The claim is not load-bearing, so a broken one must not refuse a diner."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    payload = order(("chicken_biryani", 1, "not-a-price"))

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, payload, expected_catalog_id=CATALOG
    )

    assert outcome.added == ["chicken_biryani"]
    assert await cart_lines(db, restaurant) == [(1, 32000)]


# ------------------------------------------------------------------- tenancy


async def test_an_order_naming_another_catalog_is_refused(
    db, restaurant, make_item, caplog
):
    """The payload names its own catalog, so it has to be checked.

    Without this an order assembled against one restaurant's catalog could be
    priced and cooked by another.
    """
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    with caplog.at_level("ERROR"):
        outcome = await CatalogOrderIntake(db).handle(
            restaurant, DINER,
            order(("chicken_biryani", 1, "320.00"), catalog_id="someone-elses"),
            expected_catalog_id=CATALOG,
        )

    assert outcome.added == []
    assert await cart_lines(db, restaurant) == []
    assert "different restaurant's menu" in bodies(outcome)
    assert "refused catalog order" in caplog.text


async def test_a_product_from_another_restaurant_is_not_matched(
    db, restaurant, make_item
):
    """Lookup is scoped by restaurant_id, so a slug that exists elsewhere and
    not here resolves to nothing rather than to someone else's dish."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("margherita", 1, "450.00")),
        expected_catalog_id=CATALOG,
    )

    assert outcome.added == []
    assert "couldn't match anything" in bodies(outcome)


# ---------------------------------------------------------------- resolution


async def test_an_unavailable_dish_is_named_not_silently_dropped(
    db, restaurant, make_item
):
    """"Some items were unavailable" leaves a diner unable to tell what they
    are actually getting."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    await make_item("gulab_jamun", "Gulab Jamun", 9000, available=False)

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER,
        order(("chicken_biryani", 1, "320.00"), ("gulab_jamun", 2, "90.00")),
        expected_catalog_id=CATALOG,
    )

    assert outcome.added == ["chicken_biryani"]
    assert outcome.rejected == ["Gulab Jamun"]
    text = bodies(outcome)
    assert "Gulab Jamun" in text and "off today" in text
    assert await cart_lines(db, restaurant) == [(1, 32000)]


async def test_everything_unavailable_says_so_and_adds_nothing(
    db, restaurant, make_item
):
    await make_item("gulab_jamun", "Gulab Jamun", 9000, available=False)
    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("gulab_jamun", 1, "90.00")),
        expected_catalog_id=CATALOG,
    )
    assert outcome.added == []
    assert "Gulab Jamun" in bodies(outcome)
    assert await cart_lines(db, restaurant) == []


async def test_an_empty_cart_is_handled(db, restaurant):
    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, {"catalog_id": CATALOG, "product_items": []},
        expected_catalog_id=CATALOG,
    )
    assert "empty" in bodies(outcome)


async def test_absurd_quantities_are_dropped(db, restaurant, make_item):
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    for bad in ("0", "-3", "9999", "", "two", None):
        payload = order(("chicken_biryani", 1, "320.00"))
        payload["product_items"][0]["quantity"] = bad
        outcome = await CatalogOrderIntake(db).handle(
            restaurant, DINER, payload, expected_catalog_id=CATALOG
        )
        assert outcome.added == [], bad


async def test_a_cart_with_too_many_lines_is_refused_whole(
    db, restaurant, make_item
):
    """Refused whole rather than partially applied — a half-applied giant cart
    is worse than none, because the diner cannot tell what they have."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    lines = [("chicken_biryani", 1, "320.00")] * 60

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(*lines), expected_catalog_id=CATALOG
    )

    assert outcome.added == []
    assert await cart_lines(db, restaurant) == []
    assert "smaller carts" in bodies(outcome)


# ------------------------------------------------------------------- follow-up


async def test_a_dish_with_a_required_group_triggers_the_picker(
    db, restaurant, make_item
):
    """A Meta catalog product is one price with no variations, so anything the
    dish asks about has to be collected after intake.

    This used to ask only about spice, from a hardcoded three-button list. It
    now asks whatever the dish carries, through the same renderer the chat path
    falls back to.
    """
    item = await make_item("chicken_biryani", "Chicken Biryani", 32000)
    group = await make_group(
        db, restaurant, item, "Spice level", min_select=1,
        options=(("mild", 0), ("medium", 0), ("hot", 0)),
    )

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("chicken_biryani", 1, "320.00")),
        expected_catalog_id=CATALOG,
    )

    buttons = outcome.replies[-1]["interactive"]["action"]["buttons"]
    assert [b["reply"]["title"] for b in buttons] == ["mild", "medium", "hot"]
    assert [b["reply"]["id"] for b in buttons] == [
        f"{OPTION_PREFIX}:pick:{group.id}:{o.id}" for o in group.options
    ]

    session = (
        await db.execute(
            select(DinerSession).where(DinerSession.diner_wa_id == DINER)
        )
    ).scalar_one()
    assert session.stage == AWAIT_OPTIONS


async def test_a_plain_dish_goes_straight_to_confirmation(db, restaurant, make_item):
    await make_item("coke", "Coke", 4000)

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("coke", 2, "40.00")),
        expected_catalog_id=CATALOG,
    )

    buttons = outcome.replies[-1]["interactive"]["action"]["buttons"]
    assert [b["reply"]["id"] for b in buttons] == [CONFIRM_ID, CANCEL_ID]

    session = (
        await db.execute(
            select(DinerSession).where(DinerSession.diner_wa_id == DINER)
        )
    ).scalar_one()
    assert session.stage == AWAIT_CONFIRM


async def test_the_confirmation_quotes_totals_from_the_cart(
    db, restaurant, make_item
):
    """Not from the payload. The diner is shown what they will be charged."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("chicken_biryani", 2, "1.00")),
        expected_catalog_id=CATALOG,
    )

    text = bodies(outcome)
    assert "₹640" in text          # 2 × ₹320, the MENU price
    assert "₹2" not in text        # never the claimed ₹1 × 2


async def test_below_minimum_is_explained_rather_than_offered(
    db, restaurant, make_item
):
    """No "Place order" button on a cart that cannot be placed — offering one
    that will be refused is worse than saying so."""
    restaurant.min_order_paise = 50000
    await db.commit()
    await make_item("coke", "Coke", 4000)

    outcome = await CatalogOrderIntake(db).handle(
        restaurant, DINER, order(("coke", 1, "40.00")),
        expected_catalog_id=CATALOG,
    )

    last = outcome.replies[-1]
    assert last["type"] == "text"
    assert "minimum" in last["text"]["body"]


# -------------------------------------------------------------- button ids


def test_option_button_ids_round_trip():
    assert parse_option_button(f"{OPTION_PREFIX}:pick:12:34") == (12, 34)


def test_a_malformed_button_id_is_rejected():
    for bad in (
        "",
        OPTION_PREFIX,
        f"{OPTION_PREFIX}:pick",
        f"{OPTION_PREFIX}:pick:x:1",       # not an id
        f"{OPTION_PREFIX}:other:1:2",      # not the pick verb
        "opt:pick:1:2",                    # the CHAT prefix; a different handler
    ):
        assert parse_option_button(bad) is None
