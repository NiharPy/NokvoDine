"""Fixtures for the restaurant's own rider.

Reuses the cart suite's SQLite session, restaurant and menu — the same
reasoning `tests/orders/conftest.py` gives: one definition of the test menu, so
no two suites can disagree about what a Chicken Biryani costs.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.order import Order, OrderItem, OrderStatus
from app.models.restaurant import Restaurant
from app.models.self_delivery import DeliveryPartner
from tests.cart.conftest import (  # noqa: F401
    DINER,
    db,
    menu,
    restaurant,
    sessions,
)

SECRET = "test-secret-long-enough-for-hmac-and-then-some"


@pytest.fixture(autouse=True)
def _stable_secret(monkeypatch):
    """⚠️ WITHOUT THIS EVERY TOKEN TEST IS MEANINGLESS.

    `settings.secret_key` is regenerated per process when unset
    (`app/core/config.py:secret_key_is_ephemeral`), which is exactly the
    deployment hazard `app/self_delivery/tokens.py` warns about. Pinning it here
    means the tests exercise the hash rather than accidentally proving that a
    random key never matches anything.
    """
    monkeypatch.setattr(settings, "secret_key", SECRET)
    monkeypatch.setattr(
        settings, "public_base_url", "https://example.test"
    )


@pytest_asyncio.fixture
async def self_delivering(db: AsyncSession, restaurant: Restaurant) -> Restaurant:
    """A restaurant carrying its own orders, with a fee already chosen."""
    restaurant.self_delivery = True
    restaurant.self_delivery_per_km_paise = 1_000
    await db.commit()
    await db.refresh(restaurant)
    return restaurant


@pytest_asyncio.fixture
async def rider(db: AsyncSession, restaurant: Restaurant) -> DeliveryPartner:
    partner = DeliveryPartner(
        restaurant_id=restaurant.id, name="Ravi", phone="919876543210"
    )
    db.add(partner)
    await db.commit()
    await db.refresh(partner)
    return partner


@pytest_asyncio.fixture
async def make_order(db: AsyncSession, restaurant: Restaurant, menu):
    """An accepted order with an address, ready to be marked ready."""

    async def _make(
        *,
        status: OrderStatus = OrderStatus.preparing,
        geocoded: bool = True,
        code: str = "NDTEST1",
    ) -> Order:
        order = Order(
            restaurant_id=restaurant.id,
            code=code,
            diner_wa_id=DINER,
            diner_name="Asha",
            status=status,
            subtotal_paise=76_000,
            tax_paise=3_800,
            delivery_paise=2_000,
            total_paise=81_800,
            delivery_address_text="12 Road No 1, Banjara Hills, Hyderabad",
            delivery_lat=17.4126 if geocoded else None,
            delivery_lng=78.4392 if geocoded else None,
        )
        order.items.append(
            OrderItem(
                name="Chicken Biryani",
                price_paise=38_000,
                qty=2,
                options=[{"group": "Spice", "name": "Medium", "price_paise": 0}],
            )
        )
        db.add(order)
        await db.commit()
        await db.refresh(order)
        return order

    return _make
