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

Plus the rule the console depends on: **the switch cannot be turned on without
a fee being chosen**, where NULL is "never asked" and 0 is a real answer.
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


async def test_it_cannot_be_switched_on_without_choosing_a_fee(
    client, db, restaurant, staff
):
    """⚠️ "CONFIGURE IT THE FIRST TIME" IS A SERVER RULE, NOT A UI ONE.

    A console that asked nicely would be bypassed by anything that PATCHes the
    field directly, and the restaurant would then be delivering for a fee
    nobody ever decided.
    """
    response = await _patch(client, restaurant.id, self_delivery=True)

    assert response.status_code == 400
    assert "self_delivery_fee_paise" in response.json()["detail"]

    await db.refresh(restaurant)
    assert restaurant.self_delivery is False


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


async def test_switching_off_keeps_the_configured_fee(client, db, restaurant, staff):
    """So switching back on does not have to be reconfigured.

    A kitchen whose driver is off sick for a day should not lose the number they
    chose — which is also why `self_delivery_fee_paise` is its own column rather
    than overwriting `delivery_fee_paise`.
    """
    await _patch(
        client, restaurant.id, self_delivery=True, self_delivery_fee_paise=1500
    )

    response = await _patch(client, restaurant.id, self_delivery=False)

    assert response.status_code == 200
    assert response.json()["self_delivery"] is False
    assert response.json()["self_delivery_fee_paise"] == 1500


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
