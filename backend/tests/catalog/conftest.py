"""Fixtures for the catalog suite.

Same SQLite-on-StaticPool shape as `tests/channels`, with the menu tables that
catalog sync actually diffs against.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.db import Base
from app.models.cart import Cart, CartItem  # noqa: F401  (register mappers)
from app.models.catalog import CatalogProduct  # noqa: F401
from app.models.menu_option import MenuOption, MenuOptionGroup  # noqa: F401
from app.models.menu import MenuCategory, MenuItem
from app.models.messaging import (  # noqa: F401
    BotSentMessage,
    DinerSession,
    ProcessedMessage,
)
from app.models.notification import Notification  # noqa: F401
from app.models.address import DinerAddress  # noqa: F401
from app.models.order import Order, OrderItem  # noqa: F401
from app.models.outbox import OrderEventLog, OutboxEvent  # noqa: F401
from app.models.restaurant import Restaurant
from app.models.taste import PreferenceSignal  # noqa: F401
from app.models.whatsapp import WhatsAppAccount  # noqa: F401

_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "menu_categories",
        "menu_items",
        "menu_option_groups",
        "menu_options",
        "catalog_products",
        "carts",
        # Read by `CartService.get_cart` on every call (§190) — see
        # `tests/cart/conftest.py` for why these are cart dependencies.
        "restaurant_tables",
        "table_sittings",
        "table_sitting_members",
        "cart_items",
        "processed_messages",
        "bot_sent_messages",
        "diner_sessions",
        "diner_addresses",
        "orders",
        # ⚠️ `settlements._owed` JOINS THESE ON EVERY "WHAT DO WE OWE" QUERY.
        # `split_at` is stamped when a payout SUCCEEDS, so a queued batch is the
        # only thing keeping its orders out of the owed report — the exclusion
        # reads `payout_items.live`, which means any suite that touches orders
        # needs the tables to exist even when it never writes one.
        "payouts",
        "payout_items",
        "order_items",
        "whatsapp_accounts",
        # `place_order` writes an outbox row and a taste signal in the SAME
        # transaction as the order, and queues the diner's notification too —
        # so a catalog order genuinely depends on all of these. Leaving them
        # out makes the confirm step fail on a missing table, and the
        # subsequent rollback expires the session's objects, which surfaces as
        # MissingGreenlet rather than as the actual cause.
        "outbox_events",
        "order_event_log",
        "preference_signals",
        "notifications",
    )
]


@pytest_asyncio.fixture
async def sessions():
    from sqlalchemy import event
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)

    yield async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    await engine.dispose()


@pytest_asyncio.fixture
async def db(sessions) -> AsyncSession:
    async with sessions() as session:
        yield session


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    """Product `link` is a required Meta field built from this."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "https://nokvo.test")


@pytest_asyncio.fixture
async def restaurant(db: AsyncSession) -> Restaurant:
    r = Restaurant(slug="spice_route", name="Spice Route Kitchen", tax_rate=0.05)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest_asyncio.fixture
async def make_item(db: AsyncSession, restaurant: Restaurant):
    category = MenuCategory(restaurant_id=restaurant.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)

    async def _make(
        slug: str,
        name: str,
        price_paise: int = 32000,
        *,
        image: bool = True,
        available: bool = True,
        description: str | None = "Slow-cooked in a sealed handi",
        customizable: list[str] | None = None,
    ) -> MenuItem:
        item = MenuItem(
            category_id=category.id,
            restaurant_id=restaurant.id,
            slug=slug,
            name=name,
            price_paise=price_paise,
            description=description,
            available=available,
            customizable=customizable or [],
            image_url=(
                f"https://nokvodine.blob.core.windows.net/menu-images/{slug}.jpg"
                if image
                else None
            ),
        )
        db.add(item)
        await db.commit()
        await db.refresh(item)
        return item

    return _make
