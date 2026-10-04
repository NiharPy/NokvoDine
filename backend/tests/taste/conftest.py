"""Database fixtures for the taste suite.

SQLite in memory, like `tests/cart/conftest.py`, and for the same reason: the
offline property of this suite is worth keeping, and the most important test
here — that a profile built at one restaurant leaks nothing at another — must
run on every commit rather than only when someone has Postgres to hand.

That is why `app/core/db.VectorColumn` exists. `exemplar_vectors` could be
excluded from `create_all` because no offline test touches it; the taste tables
cannot be.

TWO restaurants, always. A single-tenant fixture would make every cross-tenant
assertion here vacuously true, which is exactly how the outbox suite once
"passed" while testing nothing (see `tests/orders/test_relay_postgres.py`).
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.db import Base
from app.models.menu_option import MenuOption, MenuOptionGroup  # noqa: F401
from app.models.menu import MenuCategory, MenuItem
from app.models.restaurant import Restaurant

_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "menu_categories",
        "menu_items",
        "menu_option_groups",
        "menu_options",
        "carts",
        # Read by `CartService.get_cart` on every call (§190) — see
        # `tests/cart/conftest.py` for why these are cart dependencies.
        "restaurant_tables",
        "table_sittings",
        "table_sitting_members",
        "cart_items",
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
        "outbox_events",
        "diners",
        "taste_nodes",
        "taste_node_edges",
        "diner_taste_edges",
        "menu_item_taste_edges",
        "preference_signals",
        "notifications",
        # ⚠️ `consent.forget` REVOKES MARKETING CONSENT AS WELL AS ERASING
        # TASTES, because an erasure that deleted the suppression record would
        # return a forgotten diner to the next audience as a fresh prospect.
        # That makes this table a dependency of erasure itself, not only of
        # `tests/marketing/`.
        "diner_marketing_consent",
    )
]


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def sessions(engine):
    return async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )


@pytest_asyncio.fixture
async def db(sessions) -> AsyncSession:
    async with sessions() as session:
        yield session


@pytest_asyncio.fixture
async def vocabulary(db):
    """The seeded vocabulary. Everything else depends on it existing."""
    from app.taste.build import seed_nodes

    await seed_nodes(db)


# Two menus that overlap in CONCEPT but share no dish name, which is the whole
# thing under test: a taste formed at one has to land on the other without any
# name in common.
_MENU_A = [
    # (slug, name, veg, spice, tags, ingredients, price_paise)
    ("pbm", "Paneer Butter Masala", True, "mild",
     ["creamy", "mild", "rich"], ["paneer", "tomato", "cashew", "butter", "cream"], 34000),
    ("dal_makhani", "Dal Makhani", True, "mild",
     ["creamy", "slow cooked", "comfort"], ["black lentils", "butter", "cream"], 30000),
    ("chicken_65", "Chicken 65", False, "hot",
     ["spicy", "crispy", "hyderabadi"], ["chicken", "curry leaf", "red chilli"], 32000),
    ("gulab_jamun", "Gulab Jamun", True, "none",
     ["sweet", "warm", "classic"], ["milk solids", "sugar syrup", "cardamom"], 12000),
]
_MENU_B = [
    ("malai_kofta", "Malai Kofta", True, "mild",
     ["creamy", "rich", "mild"], ["paneer", "potato", "cashew", "cream"], 36000),
    ("kadai_paneer", "Kadai Paneer", True, "medium",
     ["tangy", "rich"], ["paneer", "bell pepper", "tomato"], 33000),
    ("andhra_chicken", "Andhra Chicken Fry", False, "hot",
     ["spicy", "fiery", "andhra"], ["chicken", "green chilli", "curry leaf"], 38000),
    ("mushroom_masala", "Mushroom Masala", True, "medium",
     ["creamy"], ["mushroom", "cream", "onion"], 31000),
]


async def _make_restaurant(db, slug: str, name: str, items) -> Restaurant:
    restaurant = Restaurant(
        slug=slug, name=name, cuisine="North Indian",
        tax_rate=0.05, min_order_paise=20000, delivery_fee_paise=3900,
        self_delivery_per_km_paise=1000,
        prep_time_minutes=25,
    )
    db.add(restaurant)
    await db.flush()

    category = MenuCategory(
        restaurant_id=restaurant.id, slug="mains", title="Main Course", sort_order=0
    )
    db.add(category)
    await db.flush()

    for order, (item_slug, item_name, veg, spice, tags, ingredients, price) in enumerate(items):
        db.add(
            MenuItem(
                category_id=category.id, restaurant_id=restaurant.id,
                slug=item_slug, name=item_name, price_paise=price,
                veg=veg, spice=spice, tags=tags, ingredients=ingredients,
                available=True, sort_order=order,
            )
        )
    await db.commit()
    return restaurant


@pytest_asyncio.fixture
async def restaurant_a(db, vocabulary) -> Restaurant:
    from app.taste.mapper import MenuTasteMapper

    restaurant = await _make_restaurant(db, "spice_route", "Spice Route Kitchen", _MENU_A)
    await MenuTasteMapper(db).map_restaurant(restaurant.id)
    return restaurant


@pytest_asyncio.fixture
async def restaurant_b(db, vocabulary) -> Restaurant:
    from app.taste.mapper import MenuTasteMapper

    restaurant = await _make_restaurant(db, "curry_leaf", "Curry Leaf Diner", _MENU_B)
    await MenuTasteMapper(db).map_restaurant(restaurant.id)
    return restaurant
