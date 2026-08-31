"""Fixtures for the delivery wallet.

Reuses the cart suite's SQLite session and restaurant, the same way
`tests/orders/` and `tests/self_delivery/` do — one definition of the test
restaurant, so no two suites can disagree about it.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.restaurant import Restaurant
from app.models.wallet import DeliveryWallet
from app.wallet import service
from tests.cart.conftest import (  # noqa: F401
    DINER,
    db,
    menu,
    other_restaurant,
    restaurant,
    sessions,
)


@pytest_asyncio.fixture
async def wallet(db: AsyncSession, restaurant: Restaurant) -> DeliveryWallet:
    """A restaurant on the prepaid model, with nothing in it yet."""
    opened = await service.open_wallet(db, restaurant.id)
    await db.commit()
    await db.refresh(opened)
    return opened


@pytest_asyncio.fixture
async def funded(db: AsyncSession, wallet: DeliveryWallet) -> DeliveryWallet:
    """The same wallet, topped up with the ~500 rupee minimum."""
    await service.credit(db, wallet, 50_000, payment_id="pay_TESTFUND")
    await db.commit()
    await db.refresh(wallet)
    return wallet
