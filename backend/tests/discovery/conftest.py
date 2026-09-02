"""Database fixtures for the discovery suite.

Same shape as `tests/cart/conftest.py` and the same reasoning: in-memory
SQLite, real models, real queries. Only the three tables discovery reads are
created, because a fixture that creates tables an endpoint cannot touch
invites the belief that it might.

One thing this suite is specifically watching: `/api/discovery/search` is the
only PUBLIC endpoint in the application, so what it returns is what any
stranger on the internet returns. Several of these tests are about the shape
of the payload rather than about matching.
"""

from __future__ import annotations

from datetime import time

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.db import Base
from app.models.menu import MenuCategory, MenuItem
from app.models.restaurant import Restaurant

_TABLES = [
    Base.metadata.tables[name]
    # ⚠️ READ ON EVERY SEARCH. Support standing is a ranking input now, so the
    # table is a genuine dependency of the search path rather than of its own
    # tests — omitting it makes discovery fail on a missing table.
    for name in (
        "restaurants",
        "menu_categories",
        "menu_items",
        "orders",
        "support_tickets",
        # ⚠️ READ ON EVERY SEARCH, to decide whether a kitchen bought a promoted
        # placement. `_promoted` filters on `status == active` in SQL, so the
        # table is a genuine dependency of the ranking rather than of its tests.
        "subscriptions",
    )
]


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)

    async with async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )() as session:
        yield session
    await engine.dispose()


async def add_restaurant(
    db: AsyncSession,
    slug: str,
    name: str,
    *,
    cuisine: str | None = None,
    area: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    whatsapp_phone: str | None = None,
    is_demo: bool = False,
    hours: str | None = None,
    opens_at: time | None = None,
    closes_at: time | None = None,
    timezone: str = "Asia/Kolkata",
    accepts_orders: bool = True,
    prep_time_minutes: int = 30,
    tags: list[str] | None = None,
) -> Restaurant:
    restaurant = Restaurant(
        slug=slug,
        name=name,
        cuisine=cuisine,
        delivery_area=area,
        latitude=latitude,
        longitude=longitude,
        whatsapp_phone=whatsapp_phone,
        is_demo=is_demo,
        hours=hours,
        opens_at=opens_at,
        closes_at=closes_at,
        timezone=timezone,
        accepts_orders=accepts_orders,
        prep_time_minutes=prep_time_minutes,
        tags=tags or [],
    )
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)
    return restaurant


async def add_item(
    db: AsyncSession,
    restaurant: Restaurant,
    name: str,
    *,
    slug: str | None = None,
    price_paise: int = 20000,
    description: str | None = None,
    tags: list[str] | None = None,
    veg: bool = True,
    available: bool = True,
    spice: str | None = None,
    popular: bool = False,
    image_url: str | None = None,
) -> MenuItem:
    category = MenuCategory(
        restaurant_id=restaurant.id, slug=f"cat-{name.lower().replace(' ', '-')}", title="Menu"
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)

    item = MenuItem(
        category_id=category.id,
        restaurant_id=restaurant.id,
        slug=slug or name.lower().replace(" ", "-"),
        name=name,
        price_paise=price_paise,
        description=description,
        tags=tags or [],
        veg=veg,
        available=available,
        spice=spice,
        popular=popular,
        image_url=image_url,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item
