"""The dispatch guards: no courier is asked for what the wallet cannot pay.

Two of the three places the prepaid rule bites. The third — refusing to go
in-house while the wallet holds money — is an HTTP rule and lives in
`tests/api/test_wallet_switch.py`, where the admin harness is.

    _queue_delivery         no dispatch row when the wallet cannot pay
    dispatcher._book        no booking, then the debit at the real price

⚠️ THE MIDDLE TWO ARE NOT REDUNDANT. `_queue_delivery` runs in the console's
transaction the moment a kitchen accepts; `_book` runs in a background loop
minutes later. A wallet that could pay then may be empty now, and only the
second check is close enough to the courier call to be worth anything.

⚠️ AND EVERY ONE OF THEM PASSES A RESTAURANT WITH NO WALLET. That is the
rollout guard: `self_delivery` defaults to false, so on release day every
restaurant is nominally on courier delivery and none has a wallet. If absence
read as a zero balance, this feature would switch off delivery platform-wide.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy import select

from app.models.delivery import Delivery, DeliveryStatus
from app.models.order import Order, OrderItem, OrderStatus
from app.models.wallet import WalletEntry, WalletEntryKind
from app.orders.service import OrderService
from app.wallet import service


# ================================================== 2 · the dispatch row


@pytest_asyncio.fixture
async def accepted(db, restaurant, menu):
    """An order with an address, sitting at `new`, ready to be accepted."""

    async def _make(code: str = "NDWALL1") -> Order:
        order = Order(
            restaurant_id=restaurant.id,
            code=code,
            diner_wa_id="919000000002",
            status=OrderStatus.new,
            subtotal_paise=45_000,
            tax_paise=2_250,
            delivery_paise=9_400,
            total_paise=56_650,
            delivery_address_text="Flat 402, Banjara Hills",
            delivery_lat=17.4239,
            delivery_lng=78.4738,
        )
        order.items.append(
            OrderItem(name="Chicken Biryani", price_paise=45_000, qty=1)
        )
        db.add(order)
        await db.commit()
        await db.refresh(order)
        return order

    return _make


@pytest_asyncio.fixture
async def courier_account(db, restaurant):
    from app.models.delivery import CourierAccount, CourierProvider

    # ⚠️ THE MODE SWITCH IS PART OF THE FIXTURE SINCE README §145.
    # `self_delivery` defaults true, and `_queue_delivery` reads it BEFORE it
    # looks for an account — so an account alone no longer puts this restaurant
    # on the dispatch path, and every wallet-enforcement assertion below would
    # be answered by the mode instead of by the wallet.
    restaurant.self_delivery = False

    account = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.fake,
        enabled=True,
        coverage={},
    )
    db.add(account)
    await db.commit()
    return account


async def _rows_for(db, order_id: int):
    return list(
        (
            await db.execute(select(Delivery).where(Delivery.order_id == order_id))
        ).scalars().all()
    )


async def test_no_dispatch_row_when_the_wallet_cannot_pay(
    db, restaurant, courier_account, accepted, wallet
):
    order = await accepted()

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert await _rows_for(db, order.id) == []


async def test_a_dispatch_row_is_written_when_the_wallet_can_pay(
    db, restaurant, courier_account, accepted, funded
):
    order = await accepted()

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    rows = await _rows_for(db, order.id)
    assert len(rows) == 1
    assert rows[0].status is DeliveryStatus.pending


async def test_a_dispatch_row_is_written_when_there_is_no_wallet_at_all(
    db, restaurant, courier_account, accepted
):
    """⚠️ THE ROLLOUT GUARD, at the point that would have broken everything."""
    order = await accepted()

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    assert len(await _rows_for(db, order.id)) == 1
