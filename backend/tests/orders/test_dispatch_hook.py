"""When accepting an order asks for a courier — and when it does not.

⚠️ THE TRIGGER IS THE FIRST TRANSITION OUT OF `new` THAT IS NOT A CANCELLATION,
and every part of that sentence is a test here. `_ALLOWED` permits forward
skips, so hooking `preparing` alone would mean a kitchen that taps straight to
`out_for_delivery` dispatches nothing at all — a bug that would look like "the
router doesn't work sometimes" and be found months later, in a restaurant.

AND IT HOOKS THE TRANSITION, NOT THE CALL. `set_status` returns early when the
status is unchanged, so a double-tapped accept must not book twice. That is the
first line of defence; the partial unique index on `deliveries` is the second.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.delivery import CourierAccount, CourierProvider, Delivery, DeliveryStatus
from app.models.order import CancelledBy, Order, OrderItem, OrderStatus, RejectionReason
from app.orders.service import OrderService


async def _order(db, restaurant, menu, *, code="ND910001", **kwargs):
    fields = {
        "restaurant_id": restaurant.id,
        "code": code,
        "diner_wa_id": "919000000099",
        "status": OrderStatus.new,
        "subtotal_paise": 34000,
        "tax_paise": 1700,
        "delivery_paise": 3900,
        "total_paise": 39600,
        "is_demo": False,
        "delivery_address_text": "Flat 402, Banjara Hills",
        "delivery_lat": 17.4239,
        "delivery_lng": 78.4738,
    }
    fields.update(kwargs)
    order = Order(**fields)
    order.items = [
        OrderItem(
            menu_item_id=menu["chicken_biryani"].id,
            name="Chicken Biryani",
            price_paise=34000,
            qty=1,
        )
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


async def _courier_routed(db, restaurant):
    """Put this restaurant on couriers rather than its own rider.

    ⚠️ NEEDED SINCE README §145, AND IT IS NOT COSMETIC. `self_delivery` now
    defaults TRUE, and `_queue_delivery` checks it BEFORE it looks for a courier
    account — so without this every test in this file would pass or fail for the
    wrong reason: the ones expecting a row would get none, and the ones
    expecting none would get their answer from the mode switch instead of from
    the thing they are actually testing.

    The state is unreachable in production now (`app/api/courier.py` refuses
    it), which is why it is written straight onto the row. The hook it exercises
    is not dead: it is the code that has to still be correct on the day a
    courier is put back.
    """
    restaurant.self_delivery = False
    await db.commit()


async def _courier(db, restaurant, *, enabled=True):
    await _courier_routed(db, restaurant)
    row = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.fake,
        enabled=enabled,
    )
    db.add(row)
    await db.commit()
    return row


async def _deliveries(db, order) -> list[Delivery]:
    return list(
        (
            await db.execute(select(Delivery).where(Delivery.order_id == order.id))
        ).scalars().all()
    )


# ------------------------------------------------------------- it fires


async def test_accepting_an_order_asks_for_a_courier(db, restaurant, menu):
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    rows = await _deliveries(db, order)
    assert len(rows) == 1
    # `pending`, not booked. Uber's latency must never sit behind the console's
    # accept button, and a failure must not land after the diner has been told
    # the kitchen is cooking.
    assert rows[0].status is DeliveryStatus.pending
    assert rows[0].provider is None


async def test_a_forward_skip_fires_it_too(db, restaurant, menu):
    """⚠️ THE ONE THAT WOULD HAVE BEEN MISSED.

    `_ALLOWED` permits any later state, and a small kitchen closing an order in
    one tap is the case it was widened for. Hooking `preparing` alone would
    dispatch nothing for exactly those restaurants.
    """
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.out_for_delivery
    )

    assert len(await _deliveries(db, order)) == 1


async def test_the_row_lands_with_the_status_change_not_after_it(
    db, restaurant, menu
):
    """One unit of work. There is no ordering in which the order moves and the
    courier request is lost — `app/models/outbox.py:3-5`, applied to a third
    write."""
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    await db.refresh(order)
    assert order.status is OrderStatus.preparing
    assert order.accepted_at is not None
    assert len(await _deliveries(db, order)) == 1


# --------------------------------------------------------- it does not fire


async def test_a_double_tapped_accept_asks_once(db, restaurant, menu):
    """THE TRANSITION, NOT THE CALL. `set_status` returns early when nothing
    changes, which is what stops one order getting two couriers."""
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)
    service = OrderService(db)

    await service.set_status(restaurant.id, order.code, OrderStatus.preparing)
    await service.set_status(restaurant.id, order.code, OrderStatus.preparing)

    assert len(await _deliveries(db, order)) == 1


async def test_advancing_again_does_not_ask_a_second_time(db, restaurant, menu):
    """`preparing -> out_for_delivery` is a real transition, but it is not the
    one out of `new`. A second row here would be a second courier for food that
    already has one."""
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)
    service = OrderService(db)

    await service.set_status(restaurant.id, order.code, OrderStatus.preparing)
    await service.set_status(restaurant.id, order.code, OrderStatus.out_for_delivery)

    assert len(await _deliveries(db, order)) == 1


async def test_rejecting_an_order_asks_for_nobody(db, restaurant, menu):
    """There is nothing to carry. Booking a driver for a cancelled order and
    cancelling it a second later is a fee for no reason."""
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id,
        order.code,
        OrderStatus.cancelled,
        reason=RejectionReason.too_busy,
        by=CancelledBy.restaurant,
    )

    assert await _deliveries(db, order) == []


async def test_an_order_with_no_address_asks_for_nobody(db, restaurant, menu):
    """Two of the three placement paths never collect one — `catalog/intake.py`
    and `api/diner.py` both call `place_order(restaurant_id, diner_wa_id)`.
    A dropoff nobody has cannot be quoted, so those keep the flat fee and the
    restaurant's own rider."""
    await _courier(db, restaurant)
    order = await _order(
        db, restaurant, menu,
        delivery_address_text=None, delivery_lat=None, delivery_lng=None,
    )

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert await _deliveries(db, order) == []


async def test_a_restaurant_with_no_courier_collects_no_rows(db, restaurant, menu):
    """⚠️ TRUE OF EVERY RESTAURANT ON THE PLATFORM TODAY.

    Without this check each of them would accumulate one delivery row per
    order, for the dispatcher to fail and the console to display — a router
    nobody switched on, generating errors for everybody.

    ⚠️ THE MODE IS SET EXPLICITLY SO THIS STILL TESTS THE COURIER LOOKUP. Since
    §145 a default restaurant is on its own rider, and would return from
    `_queue_delivery` one check EARLIER than the one this test is about — a
    green assertion that had stopped proving anything.
    """
    await _courier_routed(db, restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert await _deliveries(db, order) == []


async def test_a_disabled_courier_account_is_not_a_courier(db, restaurant, menu):
    """An account that exists is not one the restaurant agreed to use — the
    same distinction `whatsapp_accounts.status` draws."""
    await _courier(db, restaurant, enabled=False)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert await _deliveries(db, order) == []


async def test_another_restaurants_courier_does_not_count(
    db, restaurant, other_restaurant, menu
):
    """Tenancy, on the cheap pre-check as much as on the fan-out."""
    # This restaurant is courier-routed and has NO account; the other one has
    # the account. Without the first half, the empty result below would come
    # from the mode switch rather than from tenancy scoping.
    await _courier_routed(db, restaurant)
    await _courier(db, other_restaurant)
    order = await _order(db, restaurant, menu)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert await _deliveries(db, order) == []


async def test_placing_an_order_does_not_ask_for_a_courier(db, restaurant, menu):
    """Creation is not a transition. An order is written at `new` and nobody
    has agreed to cook it yet."""
    await _courier(db, restaurant)
    order = await _order(db, restaurant, menu)

    assert await _deliveries(db, order) == []
