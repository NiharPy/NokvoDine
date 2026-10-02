"""What the diner is TOLD about a delivery fee that has no number yet.

README §146 made the kitchen's own fee a rate per kilometre, which creates a
state the flat fee never had: a charge that certainly exists, is certainly not
free, and cannot be stated as an amount until an address does. Every surface
that shows money has to word that state, and there is exactly one wrong way to
do it — printing the ₹0 that stands in for the unknown, which reads as an offer
of free delivery that the address screen then charges for.

    the cart summary      `app/chat/render.py:cart_summary`
    the checkout Flow     `app/chat/order_flow_v2.py:money_lines`
    the address screen    `app/chat/order_flow_v2.py:address_data`
    the v3 cart screen    `app/chat/order_flow_v3.py:cart_data`
    the model's facts     `app/chat/composer.py:_delivery_fee_fact`

`money_lines` is pinned in `tests/cart/test_flow_quote.py`, beside the CONFIRM
screen it belongs to. This file is the rest, plus the rule the model is given —
"the model can always phrase something badly; it cannot cite evidence it was
never given", from `test_composer_popularity.py`.
"""

from __future__ import annotations

import pytest

from app.cart.service import CartService, CartTotals
from app.chat import order_flow_v2 as v2, order_flow_v3 as v3
from app.chat import render
from app.chat.composer import DELIVERY_RULES, ReplyComposer

from .conftest import DINER

#: The fixture kitchen charges ₹10/km — `tests/cart/conftest.py`.
RATE_LINE = "Delivery ₹10/km"


async def _summary(db, restaurant, menu, *, qty=1):
    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, qty)
    cart = await carts.get_cart(restaurant.id, DINER)
    totals = await carts.calculate_totals(cart, restaurant.id)
    lines = [
        type(
            "Line",
            (),
            {
                "name": "Chicken Biryani",
                "quantity": item.quantity,
                "line_total_paise": item.line_total_paise,
                "cart_item_id": item.id,
                "customizations": {},
            },
        )()
        for item in cart.items
    ]
    return render.cart_summary(lines, totals)["interactive"]["body"]["text"]


@pytest.mark.asyncio
async def test_the_cart_states_the_rate_instead_of_a_zero(db, restaurant, menu):
    body = await _summary(db, restaurant, menu)

    assert RATE_LINE in body
    assert "your address" in body
    # ⚠️ THE FAILURE THIS FILE EXISTS FOR. `Delivery ₹0` is what reading
    # `delivery_paise` alone would have printed on every cart on the platform.
    assert "Delivery ₹0" not in body


@pytest.mark.asyncio
async def test_a_kitchen_with_no_rate_says_nothing_about_delivery(
    db, restaurant, menu
):
    """NULL is "never configured" and charges nobody, so there is no rate to
    state and no charge coming. Silence is the honest line — announcing free
    delivery would be announcing a decision the restaurant never made."""
    restaurant.self_delivery_per_km_paise = None
    await db.commit()

    body = await _summary(db, restaurant, menu)

    assert "Delivery" not in body


@pytest.mark.asyncio
async def test_the_confirmation_names_the_distance_the_rate_and_the_total(db):
    """⚠️ IT IS NOT `confirm_higher_delivery`. There is no gap to name against
    a figure the diner was never shown, so it shows its working instead —
    every part of which they can check."""
    payload = render.confirm_distance_fee(3900, 3.9, 1000, total_paise=46650)
    body = payload["interactive"]["body"]["text"]

    assert "₹39" in body and "3.9 km" in body and "₹10/km" in body
    assert "₹466.50 in total" in body
    assert "Nothing has been ordered yet." in body
    # The old wording would have apologised for a promise nobody made.
    assert "not the" not in body


# ------------------------------------------------------------- what the model reads


async def _facts(db, restaurant):
    return await ReplyComposer(db)._facts(restaurant.id, DINER)


@pytest.mark.asyncio
async def test_the_model_is_given_the_rate_and_the_rule_for_it(db, restaurant, menu):
    """⚠️ IT USED TO BE HANDED `delivery_fee_paise`, WHICH IS THE COURIER'S
    ADVERTISED FEE — a number no bill on this platform has charged since README
    §145. A diner asking "how much is delivery?" was told ₹39, flat, forever."""
    restaurant.delivery_radius_km = 8.0
    await db.commit()

    block = await _facts(db, restaurant)

    assert "DELIVERY FEE: ₹10 per km" in block
    assert "up to 8 km" in block
    assert "once they share an address" in block


@pytest.mark.asyncio
async def test_a_cart_with_no_address_is_not_reported_as_a_final_total(
    db, restaurant, menu
):
    """The model is told the delivery line is still to come, so it cannot read
    the TOTAL beside it as the amount payable."""
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    block = await _facts(db, restaurant)
    cart = block.split("DINER'S CURRENT CART:", 1)[1]

    assert "delivery ₹10/km (not yet added — no address)" in cart
    assert "so far" in cart


@pytest.mark.asyncio
async def test_the_rules_ride_along_only_where_the_fee_is_a_rate(
    db, restaurant, menu, monkeypatch
):
    """The conditional pattern `POPULARITY_RULES` establishes: a restaurant
    whose fee is already a final number must keep exactly today's prompt."""
    assert "per km" in await _facts(db, restaurant)

    restaurant.self_delivery_per_km_paise = 0
    await db.commit()

    assert "per km" not in await _facts(db, restaurant)
    assert "DELIVERY FEE: free" in await _facts(db, restaurant)
    assert "PER KILOMETRE" in DELIVERY_RULES


# ------------------------------------------------------------- the two Flow screens


def _totals(**kwargs) -> CartTotals:
    base = dict(
        subtotal_paise=42000, tax_paise=2100, delivery_paise=0, service_paise=750,
        total_paise=44850, tax_included=False, item_count=1, meets_minimum=True,
        minimum_paise=0, delivery_per_km_paise=1000,
    )
    return CartTotals(**{**base, **kwargs})


def test_the_address_screen_stops_claiming_delivery_is_in_the_total():
    """⚠️ THE WORST SCREEN IN THE PRODUCT TO SAY THIS ON, AND IT SAID IT.

    "Total ₹448.50, including tax, delivery and the ₹7.50 platform fee" was
    written when delivery was flat and already in the total. On a per-kilometre
    kitchen the diner is one tap from giving the address that creates the
    charge — so the sentence named a final amount immediately before it grew,
    on the one screen where the growth is guaranteed.
    """
    line = v2.address_data(_totals(), [], "https://x/legal")["total_line"]

    assert "including tax, delivery" not in line
    assert "₹10/km" in line and "once you choose an address" in line


def test_the_address_screen_keeps_its_sentence_when_delivery_is_settled():
    """A kitchen with a distance behind its fee, or none to charge, gets
    exactly the wording it always had — the conditional is the whole point."""
    settled = _totals(
        delivery_paise=3900, total_paise=48750, delivery_per_km_paise=1000,
        delivery_km=3.9,
    )

    line = v2.address_data(settled, [], "https://x/legal")["total_line"]

    assert line.startswith("Total ₹487.50, including tax, delivery")


def test_the_v3_cart_screen_names_the_rate_beside_its_total():
    """That screen's total is genuinely before delivery. A number that grows
    for no stated reason is the complaint; a number the diner was warned about
    is a price."""
    line = v3.cart_data([], _totals())[0]["total_line"]

    assert line == "Total ₹448.50 + delivery, ₹10/km"
