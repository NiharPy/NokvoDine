"""Fixtures for customer support tickets."""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderItem, OrderStatus
from app.models.restaurant import Restaurant
from tests.cart.conftest import (  # noqa: F401
    DINER,
    db,
    menu,
    other_restaurant,
    restaurant,
    sessions,
)


@pytest_asyncio.fixture
async def make_order(db: AsyncSession, restaurant: Restaurant):
    async def _make(
        *, code: str = "NDSUP01", status: OrderStatus = OrderStatus.preparing
    ) -> Order:
        order = Order(
            restaurant_id=restaurant.id,
            code=code,
            diner_wa_id=DINER,
            diner_name="Asha",
            status=status,
            subtotal_paise=45_000,
            tax_paise=2_250,
            delivery_paise=3_000,
            total_paise=50_250,
            delivery_address_text="Flat 402, Banjara Hills",
        )
        order.items.append(
            OrderItem(name="Chicken Biryani", price_paise=45_000, qty=1)
        )
        db.add(order)
        await db.commit()
        await db.refresh(order)
        return order

    return _make
