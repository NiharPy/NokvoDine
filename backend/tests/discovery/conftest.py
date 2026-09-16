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
from app.orders.admission import local_now

#: The timezone `add_restaurant` gives every fixture kitchen. "Is it open" is
#: asked in the restaurant's own zone (`app/api/discovery.py:_open_now`), so a
#: window that means "closed" has to be built against this clock and not the
#: runner's.
FIXTURE_TIMEZONE = "Asia/Kolkata"


def shut_window() -> tuple[time, time]:
    """Opening hours a fixture kitchen is CLOSED for, whatever time it is now.

    ⚠️ `opens_at=time(3), closes_at=time(4)` WAS WRITTEN INLINE IN THREE TESTS,
    and it is an assertion that holds 23 hours a day. At 03:23 IST the kitchen
    named "shut" is open, it is also the nearest one, and so it ranks first —
    which is how CI came to fail at 3am with three red tests in discovery code
    nobody had touched, blocking a deploy that had nothing to do with it.

    Two candidates twelve hours apart, so `now` cannot be inside both. Neither
    crosses midnight, so `is_open_at`'s wrap-around branch never applies and
    the window means precisely what it reads as.
    """
    now = local_now(FIXTURE_TIMEZONE).time()
    early = (time(2), time(3))
    late = (time(14), time(15))
    return late if early[0] <= now < early[1] else early

_TABLES = [
    Base.metadata.tables[name]
    # ⚠️ READ ON EVERY SEARCH. Support standing is a ranking input now, so the
    # table is a genuine dependency of the search path rather than of its own
    # tests — omitting it makes discovery fail on a missing table.
    for name in (
        "restaurants",
        "menu_categories",
        "menu_items",
        "menu_option_groups",
        "menu_options",
        "orders",
        # ⚠️ `settlements._owed` JOINS THESE ON EVERY "WHAT DO WE OWE" QUERY.
        # `split_at` is stamped when a payout SUCCEEDS, so a queued batch is the
        # only thing keeping its orders out of the owed report — the exclusion
        # reads `payout_items.live`, which means any suite that touches orders
        # needs the tables to exist even when it never writes one.
        "payouts",
        "payout_items",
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
