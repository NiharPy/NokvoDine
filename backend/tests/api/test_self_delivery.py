"""The restaurant's own delivery person, and the router switched off.

⚠️ THIS IS NOT `flat_delivery_fee`, AND THE DIFFERENCE IS THE WHOLE FEATURE.
A flat fee still ROUTES: a courier is quoted, chosen by price and booked, and
the restaurant absorbs the gap. Self-delivery turns the machinery off — nobody
is quoted, nobody is booked, and no `deliveries` row is written at all, because
the kitchen has a driver standing in it.

Three things have to hold together, and each is a different module:

    the fee shown              `app/cart/service.py:calculate_totals`
    no courier quoted          `app/chat/navigation.py:_price_delivery`
    no courier dispatched      `app/orders/service.py:_queue_delivery`

⚠️ **THE FEE IS A RATE PER KILOMETRE SINCE README §146**, capped at ₹10/km, so
"the fee shown" is `rate × distance` and there is nothing to show until an
address exists. NULL still means "never asked" and 0 still means "asked, and
they said free" — but nothing seeds the column any more: §145's seed copied a
flat courier fee in, and copying a per-delivery number into a per-kilometre one
would have set the maximum legal rate on every restaurant advertising ₹10 or
more. NULL simply charges nobody until a person chooses.

⚠️ AND THE SWITCH NO LONGER HAS AN OFF POSITION. Every courier is out of
rotation, so this is not "the router switched off" as an option a restaurant
picks; it is the only way an order gets delivered at all.
"""

from __future__ import annotations

import pytest

from app.models import Restaurant, UserRole
from app.models.restaurant import SELF_DELIVERY_PER_KM_CAP_PAISE


@pytest.fixture
async def staff(client, make_user, sign_in):
    sign_in(client, await make_user("staff", role=UserRole.superadmin))


def _patch(client, restaurant_id: int, **body):
    return client.patch(f"/api/admin/restaurants/{restaurant_id}", json=body)


# ------------------------------------------------- configuring it the first time


async def test_an_unconfigured_rate_is_left_exactly_as_it_was(
    client, db, restaurant, staff
):
    """⚠️ THIS ASSERTED A 400, THEN A SEED, AND IS NOW NEITHER.

    "Do not switch self-delivery ON without choosing a fee" protected a real
    moment while the switch could be off (pre-§145). §145 replaced it with a
    seed from `delivery_fee_paise`, because the switch was always on and the
    refusal had started firing on unrelated PATCHes.

    §146 deletes the seed rather than translating it: the column now holds
    rupees per KILOMETRE, and `delivery_fee_paise` is rupees per delivery, so
    the copy would have handed the cap to everyone advertising ₹10 or more.
    NULL survives, charges nothing, and the console asks.
    """
    restaurant.delivery_fee_paise = 2_500
    restaurant.self_delivery_per_km_paise = None
    await db.commit()

    response = await _patch(client, restaurant.id, self_delivery=True)

    assert response.status_code == 200

    await db.refresh(restaurant)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_per_km_paise is None


async def test_an_unrelated_patch_is_not_refused_over_a_null_rate(
    client, db, restaurant, staff
):
    """The reason §145 stopped refusing, kept as a test after the seed went.

    Renaming a restaurant must not fail because of a money column the request
    never mentioned — whichever way the NULL is handled.
    """
    restaurant.self_delivery_per_km_paise = None
    await db.commit()

    response = await _patch(client, restaurant.id, name="Renamed Kitchen")

    assert response.status_code == 200
    await db.refresh(restaurant)
    assert restaurant.name == "Renamed Kitchen"
    assert restaurant.self_delivery_per_km_paise is None


async def test_switching_on_with_a_fee_in_one_request_works(
    client, db, restaurant, staff
):
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_per_km_paise=800
    )

    assert response.status_code == 200
    body = response.json()
    assert body["self_delivery"] is True
    assert body["self_delivery_per_km_paise"] == 800


async def test_zero_is_a_real_choice_not_an_unconfigured_one(
    client, db, restaurant, staff
):
    """⚠️ FREE DELIVERY IS AN ANSWER.

    NULL means "never asked" and 0 means "asked, and they said free". Collapsing
    the two would re-prompt a restaurant that already decided, every time.
    """
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_per_km_paise=0
    )

    assert response.status_code == 200
    assert response.json()["self_delivery_per_km_paise"] == 0
    assert response.json()["self_delivery"] is True


async def test_the_fee_can_be_edited_afterwards(client, db, restaurant, staff):
    """"They should also be able to edit it" — without re-sending the switch."""
    await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_per_km_paise=500
    )

    response = await _patch(client, restaurant.id, self_delivery_per_km_paise=900)

    assert response.status_code == 200
    assert response.json()["self_delivery_per_km_paise"] == 900
    assert response.json()["self_delivery"] is True


async def test_it_cannot_be_switched_off_at_all(client, db, restaurant, staff):
    """⚠️ THIS USED TO TEST THAT SWITCHING OFF KEPT THE CONFIGURED FEE, so that
    a kitchen whose driver was off sick for a day did not lose the number they
    chose. There is no "off" any more (README §145): with no courier in
    rotation it selects nobody, and the order is cooked with nothing assigned
    to carry it and no row written to show it.

    The fee still lives in its own column for the reason it always did — it is
    not `delivery_fee_paise` and must not overwrite it.
    """
    await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_per_km_paise=750
    )

    response = await _patch(client, restaurant.id, self_delivery=False)

    assert response.status_code == 400
    assert "no delivery partners" in response.json()["detail"]

    await db.refresh(restaurant)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_per_km_paise == 750


# ------------------------------------------------------------------- the cap


async def test_the_rate_is_capped_at_ten_rupees_a_kilometre(client, restaurant, staff):
    response = await _patch(
        client,
        restaurant.id,
        self_delivery=True,
        self_delivery_per_km_paise=SELF_DELIVERY_PER_KM_CAP_PAISE + 1,
    )
    assert response.status_code == 422


async def test_exactly_ten_rupees_a_kilometre_is_allowed(client, restaurant, staff):
    """The cap is inclusive — ₹10/km is the limit, not the first refused value."""
    response = await _patch(
        client,
        restaurant.id,
        self_delivery=True,
        self_delivery_per_km_paise=SELF_DELIVERY_PER_KM_CAP_PAISE,
    )
    assert response.status_code == 200
    assert response.json()["self_delivery_per_km_paise"] == 1000


async def test_a_negative_fee_is_refused(client, restaurant, staff):
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_per_km_paise=-1
    )
    assert response.status_code == 422


def test_the_cap_has_exactly_one_definition():
    """⚠️ THE VALIDATOR READS THE MODEL'S CONSTANT.

    Three literals — model, schema, console — would drift, and the one that
    drifted upward would be a real charge on a real diner.
    """
    from app.schemas.admin import _RestaurantFields

    field = _RestaurantFields.model_fields["self_delivery_per_km_paise"]
    ceilings = [m.le for m in field.metadata if hasattr(m, "le")]
    assert ceilings == [SELF_DELIVERY_PER_KM_CAP_PAISE]
    assert SELF_DELIVERY_PER_KM_CAP_PAISE == 1_000  # ₹10 per kilometre


# ------------------------------------------------------------- what it changes


async def _one_item_cart(db, restaurant, *, wa_id="919000000000"):
    """A cart with something in it, so the delivery fee is actually reached."""
    from app.cart.service import CartService
    from app.models.menu import MenuCategory, MenuItem

    category = MenuCategory(
        restaurant_id=restaurant.id, slug="mains", title="Mains"
    )
    db.add(category)
    await db.flush()
    item = MenuItem(
        restaurant_id=restaurant.id, category_id=category.id,
        slug="biryani", name="Biryani", price_paise=30_000, available=True,
    )
    db.add(item)
    await db.commit()

    service = CartService(db)
    await service.add_item(restaurant.id, wa_id, item.id, 1)
    return service, await service.get_cart(restaurant.id, wa_id)


#: A kitchen and a door 3.9 km apart, by `app/core/geo.py`. Real coordinates,
#: so the distance below is measured rather than asserted into existence.
KITCHEN = (17.4126, 78.4392)
DOOR = (17.4239, 78.4738)


def _door():
    """The shape `calculate_totals` reads an address through: two coordinates.

    A `SimpleNamespace` rather than a `DinerAddress`, because what is being
    pinned here is the arithmetic, and the arithmetic reads nothing else.
    """
    from types import SimpleNamespace

    return SimpleNamespace(latitude=DOOR[0], longitude=DOOR[1])


async def test_the_diner_is_charged_the_rate_times_the_distance(db, restaurant):
    """`calculate_totals` is the only place these numbers are produced.

    ₹8/km over 3.9 km is ₹31.20. `delivery_fee_paise` is set to something
    different on purpose: it is the COURIER-mode fee, and a self-delivering
    restaurant must not be billing from it.
    """
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 800
    restaurant.delivery_fee_paise = 9999
    restaurant.latitude, restaurant.longitude = KITCHEN
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(cart, restaurant.id, address=_door())

    assert totals.delivery_paise == 3120
    assert totals.delivery_km == 3.9
    assert not totals.unpriced_delivery


async def test_with_no_address_there_is_a_rate_and_no_charge(db, restaurant):
    """⚠️ THE DIFFERENCE BETWEEN "FREE" AND "NOT PRICED YET", WHICH EVERY
    RENDERER READS. A cart is looked at long before an address exists, and a ₹0
    delivery line on one of those screens is an offer of free delivery that the
    address screen then charges for."""
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 800
    restaurant.latitude, restaurant.longitude = KITCHEN
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(cart, restaurant.id)

    assert totals.delivery_paise == 0
    assert totals.delivery_per_km_paise == 800
    assert totals.unpriced_delivery


async def test_a_kitchen_with_no_coordinates_cannot_charge_a_distance(db, restaurant):
    """No coordinates on the KITCHEN is the same "not knowable" as none on the
    address — and it must never come out as nought kilometres, which would put
    every diner next door and deliver to them free."""
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 800
    restaurant.latitude = restaurant.longitude = None
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(cart, restaurant.id, address=_door())

    assert totals.delivery_paise == 0
    assert totals.unpriced_delivery


async def test_an_empty_cart_is_never_charged_for_delivery(db, restaurant):
    """The empty-cart rule wins first — there is nothing to carry."""
    from app.cart.service import CartService

    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 2000
    restaurant.latitude, restaurant.longitude = KITCHEN
    await db.commit()

    service = CartService(db)
    totals = await service.calculate_totals(None, restaurant.id, address=_door())

    assert totals.delivery_paise == 0
    # ⚠️ AND NO RATE EITHER. `unpriced_delivery` means "a charge is coming once
    # we know where"; nothing is coming for an empty cart, and a renderer that
    # said "₹20/km" under one would be quoting for an order that does not exist.
    assert totals.delivery_per_km_paise is None
    assert not totals.unpriced_delivery


async def test_a_courier_quote_never_overrides_the_restaurants_own_fee(db, restaurant):
    """⚠️ THE OVERRIDE CARRIES A COURIER'S PRICE, AND THERE IS NO COURIER HERE.

    Honouring one would bill a diner an aggregator's price for a delivery the
    kitchen is doing itself. The precedence is stated by the ordering in
    `calculate_totals`, and this is what pins it.
    """
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 800
    restaurant.latitude, restaurant.longitude = KITCHEN
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(
        cart,
        restaurant.id,
        delivery_paise_override=17_254,  # an Uber quote
        address=_door(),
    )

    assert totals.delivery_paise == 3120


async def test_no_delivery_row_is_written_for_a_self_delivering_restaurant(
    db, restaurant
):
    """⚠️ THE ACTUAL SWITCH: the router is off.

    Checked even though the restaurant HAS an enabled courier account — turning
    on self-delivery for the evening must not require tearing down credentials
    you want back tomorrow.
    """
    from sqlalchemy import func, select

    from app.models.delivery import CourierAccount, CourierProvider, Delivery
    from app.models.order import Order, OrderStatus
    from app.orders.service import OrderService

    db.add(CourierAccount(
        restaurant_id=restaurant.id, provider=CourierProvider.fake, enabled=True,
    ))
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 2000
    order = Order(
        restaurant_id=restaurant.id, code="NDSELF1", status=OrderStatus.new,
        diner_wa_id="919000000000", subtotal_paise=30_000, tax_paise=0,
        delivery_paise=2000, total_paise=32_000,
        delivery_address_text="Road No 36, Jubilee Hills",
    )
    db.add(order)
    await db.commit()

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    rows = (
        await db.execute(
            select(func.count()).select_from(Delivery)
            .where(Delivery.order_id == order.id)
        )
    ).scalar_one()
    assert rows == 0


async def test_the_router_still_runs_when_the_switch_is_off(db, restaurant):
    """The control case — otherwise the test above would pass on a broken hook."""
    from sqlalchemy import func, select

    from app.models.delivery import CourierAccount, CourierProvider, Delivery
    from app.models.order import Order, OrderStatus
    from app.orders.service import OrderService

    db.add(CourierAccount(
        restaurant_id=restaurant.id, provider=CourierProvider.fake, enabled=True,
    ))
    restaurant.self_delivery = False
    order = Order(
        restaurant_id=restaurant.id, code="NDROUTE1", status=OrderStatus.new,
        diner_wa_id="919000000000", subtotal_paise=30_000, tax_paise=0,
        delivery_paise=4500, total_paise=34_500,
        delivery_address_text="Road No 36, Jubilee Hills",
    )
    db.add(order)
    await db.commit()

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    rows = (
        await db.execute(
            select(func.count()).select_from(Delivery)
            .where(Delivery.order_id == order.id)
        )
    ).scalar_one()
    assert rows == 1
