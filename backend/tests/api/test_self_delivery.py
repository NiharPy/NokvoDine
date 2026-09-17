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

Plus the rule the console depends on: **the fee column is never left NULL**,
where NULL is "never asked" and 0 is a real answer. That used to be enforced by
refusing to switch self-delivery on without one; since README §145 the switch is
always on, so it is enforced by seeding instead — see the first test.

⚠️ AND THE SWITCH NO LONGER HAS AN OFF POSITION. Every courier is out of
rotation, so this is not "the router switched off" as an option a restaurant
picks; it is the only way an order gets delivered at all.
"""

from __future__ import annotations

import pytest

from app.models import Restaurant, UserRole
from app.models.restaurant import SELF_DELIVERY_FEE_CAP_PAISE


@pytest.fixture
async def staff(client, make_user, sign_in):
    sign_in(client, await make_user("staff", role=UserRole.superadmin))


def _patch(client, restaurant_id: int, **body):
    return client.patch(f"/api/admin/restaurants/{restaurant_id}", json=body)


# ------------------------------------------------- configuring it the first time


async def test_an_unconfigured_fee_is_seeded_from_the_advertised_one(
    client, db, restaurant, staff
):
    """⚠️ THIS ASSERTED A 400 UNTIL README §145, AND THE REFUSAL HAD TO GO.

    "Do not switch self-delivery ON without choosing a fee" protected a real
    moment while the switch could be off. It is always on now, so the rule
    stopped describing a choice anybody makes and started firing on unrelated
    PATCHes — a restaurant could not be renamed while its fee column was NULL.

    What replaces it keeps the column non-NULL without inventing a number:
    `delivery_fee_paise` is what this restaurant already advertises and what
    its diners were always going to pay. Same seed as `create_restaurant` and
    as migration `c81f4a27e6d3`, so a row cannot acquire a NULL fee by any
    route.
    """
    restaurant.delivery_fee_paise = 2_500
    restaurant.self_delivery_fee_paise = None
    await db.commit()

    response = await _patch(client, restaurant.id, self_delivery=True)

    assert response.status_code == 200

    await db.refresh(restaurant)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_fee_paise == 2_500


async def test_the_seed_respects_the_cap(client, db, restaurant, staff):
    """`delivery_fee_paise` is uncapped — it was a courier's advertised fee —
    and `self_delivery_fee_paise` is not. Seeding must not smuggle a number
    past a bound the API enforces everywhere else."""
    restaurant.delivery_fee_paise = SELF_DELIVERY_FEE_CAP_PAISE + 5_000
    restaurant.self_delivery_fee_paise = None
    await db.commit()

    assert (await _patch(client, restaurant.id, self_delivery=True)).status_code == 200

    await db.refresh(restaurant)
    assert restaurant.self_delivery_fee_paise == SELF_DELIVERY_FEE_CAP_PAISE


async def test_switching_on_with_a_fee_in_one_request_works(
    client, db, restaurant, staff
):
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=2000
    )

    assert response.status_code == 200
    body = response.json()
    assert body["self_delivery"] is True
    assert body["self_delivery_fee_paise"] == 2000


async def test_zero_is_a_real_choice_not_an_unconfigured_one(
    client, db, restaurant, staff
):
    """⚠️ FREE DELIVERY IS AN ANSWER.

    NULL means "never asked" and 0 means "asked, and they said free". Collapsing
    the two would re-prompt a restaurant that already decided, every time.
    """
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=0
    )

    assert response.status_code == 200
    assert response.json()["self_delivery_fee_paise"] == 0
    assert response.json()["self_delivery"] is True


async def test_the_fee_can_be_edited_afterwards(client, db, restaurant, staff):
    """"They should also be able to edit it" — without re-sending the switch."""
    await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=1000
    )

    response = await _patch(client, restaurant.id, self_delivery_fee_paise=2500)

    assert response.status_code == 200
    assert response.json()["self_delivery_fee_paise"] == 2500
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
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=1500
    )

    response = await _patch(client, restaurant.id, self_delivery=False)

    assert response.status_code == 400
    assert "no delivery partners" in response.json()["detail"]

    await db.refresh(restaurant)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_fee_paise == 1500


# ------------------------------------------------------------------- the cap


async def test_the_fee_is_capped_at_thirty_rupees(client, restaurant, staff):
    response = await _patch(
        client,
        restaurant.id,
        self_delivery=True,
        self_delivery_fee_paise=SELF_DELIVERY_FEE_CAP_PAISE + 1,
    )
    assert response.status_code == 422


async def test_exactly_thirty_rupees_is_allowed(client, restaurant, staff):
    """The cap is inclusive — ₹30 is the limit, not the first refused value."""
    response = await _patch(
        client,
        restaurant.id,
        self_delivery=True,
        self_delivery_fee_paise=SELF_DELIVERY_FEE_CAP_PAISE,
    )
    assert response.status_code == 200
    assert response.json()["self_delivery_fee_paise"] == 3000


async def test_a_negative_fee_is_refused(client, restaurant, staff):
    response = await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=-1
    )
    assert response.status_code == 422


def test_the_cap_has_exactly_one_definition():
    """⚠️ THE VALIDATOR READS THE MODEL'S CONSTANT.

    Three literals — model, schema, console — would drift, and the one that
    drifted upward would be a real charge on a real diner.
    """
    from app.schemas.admin import _RestaurantFields

    field = _RestaurantFields.model_fields["self_delivery_fee_paise"]
    ceilings = [m.le for m in field.metadata if hasattr(m, "le")]
    assert ceilings == [SELF_DELIVERY_FEE_CAP_PAISE]
    assert SELF_DELIVERY_FEE_CAP_PAISE == 3_000  # ₹30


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


async def test_the_diner_is_charged_the_restaurants_own_fee(db, restaurant):
    """`calculate_totals` is the only place these numbers are produced.

    `delivery_fee_paise` is set to something different on purpose: it is the
    COURIER-mode fee, and a self-delivering restaurant must not be billing from
    it.
    """
    restaurant.self_delivery = True
    restaurant.self_delivery_fee_paise = 2000
    restaurant.delivery_fee_paise = 9999
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(cart, restaurant.id)

    assert totals.delivery_paise == 2000


async def test_an_empty_cart_is_never_charged_for_delivery(db, restaurant):
    """The empty-cart rule wins first — there is nothing to carry."""
    from app.cart.service import CartService

    restaurant.self_delivery = True
    restaurant.self_delivery_fee_paise = 2000
    await db.commit()

    service = CartService(db)
    totals = await service.calculate_totals(None, restaurant.id)

    assert totals.delivery_paise == 0


async def test_a_courier_quote_never_overrides_the_restaurants_own_fee(db, restaurant):
    """⚠️ THE OVERRIDE CARRIES A COURIER'S PRICE, AND THERE IS NO COURIER HERE.

    Honouring one would bill a diner an aggregator's price for a delivery the
    kitchen is doing itself. The precedence is stated by the ordering in
    `calculate_totals`, and this is what pins it.
    """
    restaurant.self_delivery = True
    restaurant.self_delivery_fee_paise = 2000
    service, cart = await _one_item_cart(db, restaurant)

    totals = await service.calculate_totals(
        cart, restaurant.id, delivery_paise_override=17_254  # an Uber quote
    )

    assert totals.delivery_paise == 2000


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
    restaurant.self_delivery_fee_paise = 2000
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
