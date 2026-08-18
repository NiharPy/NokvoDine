"""The taste graph against real Postgres.

The offline suite runs on SQLite, where `VectorColumn` degrades to JSON and the
HNSW indexes compile to ordinary ones. That is the right trade — it keeps the
cross-tenant leak test running on every commit — but it means four things are
untested there and are exactly the things that break in production:

  * the pgvector columns really are `vector(1536)`, not JSON
  * both HNSW indexes exist, with cosine ops matching the `<=>` operator
  * the partial index on `preference_signals` is really partial
  * a cross-restaurant profile transfers through real SQL, not SQLAlchemy's
    SQLite emulation of it

Skips without `DATABASE_URL`, like `tests/cart/test_postgres_constraints.py`
and `tests/orders/test_relay_postgres.py`. Creates and drops its own tenants, so
it never reads or writes the demo restaurant's rows.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.menu import MenuCategory, MenuItem
from app.models.restaurant import Restaurant
from app.models.taste import DinerTasteEdge, Polarity
from app.taste import consent
from app.taste.graph import get_or_create_diner, profile_for, record
from app.taste.mapper import MenuTasteMapper
from app.taste.render import leaks, render_profile

DATABASE_URL = os.environ.get("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith("postgresql"),
    reason="pgvector and index introspection need Postgres; set DATABASE_URL",
)

SUFFIX = uuid.uuid4().hex[:8]
SLUG_A = f"pgtaste_a_{SUFFIX}"
SLUG_B = f"pgtaste_b_{SUFFIX}"
DINER = f"9199{SUFFIX[:8]}"


@pytest_asyncio.fixture
async def pg():
    engine = create_async_engine(DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        yield factory
    finally:
        async with factory() as db:
            # Order matters: edges reference diners and restaurants, and the
            # diner row is global so it is not cascaded by dropping a tenant.
            await db.execute(
                text("DELETE FROM preference_signals WHERE diner_wa_id = :d"),
                {"d": DINER},
            )
            await db.execute(
                text(
                    "DELETE FROM diner_taste_edges WHERE diner_id IN "
                    "(SELECT id FROM diners WHERE wa_id = :d)"
                ),
                {"d": DINER},
            )
            await db.execute(text("DELETE FROM diners WHERE wa_id = :d"), {"d": DINER})
            await db.execute(
                text("DELETE FROM restaurants WHERE slug IN (:a, :b)"),
                {"a": SLUG_A, "b": SLUG_B},
            )
            await db.commit()
        await engine.dispose()


async def _tenant(db, slug: str, name: str, items) -> Restaurant:
    restaurant = Restaurant(
        slug=slug, name=name, cuisine="North Indian", tax_rate=0.05,
        min_order_paise=20000, delivery_fee_paise=3900, prep_time_minutes=25,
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
                slug=item_slug, name=item_name, price_paise=price, veg=veg,
                spice=spice, tags=tags, ingredients=ingredients,
                available=True, sort_order=order,
            )
        )
    await db.commit()
    await MenuTasteMapper(db).map_restaurant(restaurant.id)
    return restaurant


_A = [
    ("a_pbm", "Paneer Butter Masala", True, "mild", ["creamy", "mild", "rich"],
     ["paneer", "cashew", "butter", "cream"], 34000),
    ("a_c65", "Chicken 65", False, "hot", ["spicy", "crispy", "hyderabadi"],
     ["chicken", "red chilli"], 32000),
]
_B = [
    ("b_kofta", "Malai Kofta", True, "mild", ["creamy", "rich", "mild"],
     ["paneer", "potato", "cashew", "cream"], 36000),
    ("b_andhra", "Andhra Chicken Fry", False, "hot", ["spicy", "fiery", "andhra"],
     ["chicken", "green chilli"], 38000),
]


# ----------------------------------------------------------------- schema
async def test_the_vector_columns_are_really_vectors(pg):
    """On SQLite these are JSON. If they were JSON here, every similarity
    query in Phase 2 would silently be a string comparison."""
    async with pg() as db:
        rows = dict(
            (
                await db.execute(
                    text(
                        "SELECT table_name || '.' || column_name, udt_name "
                        "FROM information_schema.columns "
                        "WHERE (table_name, column_name) IN "
                        "(('diners','taste_embedding'), ('taste_nodes','embedding'))"
                    )
                )
            ).all()
        )
    assert rows == {
        "diners.taste_embedding": "vector",
        "taste_nodes.embedding": "vector",
    }


async def test_both_hnsw_indexes_exist_with_cosine_ops(pg):
    """The ops class has to match the `<=>` operator the queries use, or the
    index is built and never chosen."""
    async with pg() as db:
        defs = dict(
            (
                await db.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE indexname IN "
                        "('ix_diners_taste_embedding_hnsw',"
                        " 'ix_taste_nodes_embedding_hnsw')"
                    )
                )
            ).all()
        )
    assert len(defs) == 2, f"missing HNSW index: {sorted(defs)}"
    for name, definition in defs.items():
        assert "hnsw" in definition.lower(), name
        assert "vector_cosine_ops" in definition, name


async def test_the_pending_signal_index_is_partial(pg):
    """It stays small only if it is partial — and processed rows accumulate
    forever by design, so this is what keeps the projector's query cheap."""
    async with pg() as db:
        definition = (
            await db.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE indexname = 'ix_preference_signals_pending'"
                )
            )
        ).scalar_one()
    assert "WHERE" in definition.upper()
    assert "pending" in definition


async def test_the_unique_constraint_keeps_sources_separate(pg):
    """One row per (diner, node, polarity, source restaurant). If the source
    were not part of the key, provenance would collapse and consent could not
    be enforced as a WHERE clause."""
    async with pg() as db:
        columns = [
            r[0]
            for r in (
                await db.execute(
                    text(
                        "SELECT a.attname FROM pg_constraint c "
                        "JOIN pg_attribute a ON a.attrelid = c.conrelid "
                        "AND a.attnum = ANY(c.conkey) "
                        "WHERE c.conname = 'uq_diner_taste_edge'"
                    )
                )
            ).all()
        ]
    assert set(columns) == {
        "diner_id", "node_key", "polarity", "source_restaurant_id"
    }


# ------------------------------------------------------------- behaviour
async def test_a_profile_transfers_across_tenants_on_real_postgres(pg):
    """The whole feature, end to end, through real SQL."""
    async with pg() as db:
        a = await _tenant(db, SLUG_A, "PG Taste A", _A)
        b = await _tenant(db, SLUG_B, "PG Taste B", _B)

        diner = await get_or_create_diner(db, DINER)
        for key in ("paneer", "creamy", "mild"):
            for _ in range(2):
                await record(
                    db, diner_id=diner.id, node_key=key,
                    polarity=Polarity.likes, weight=1.0, restaurant_id=a.id,
                )
        await db.commit()

        # Without consent: nothing crosses.
        assert (
            await profile_for(db, diner_wa_id=DINER, restaurant_id=b.id)
        ).is_empty()

        await consent.grant(db, DINER)
        profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=b.id)

        assert not profile.is_empty()
        assert profile.cross_restaurant is True
        assert "Malai Kofta" in {n for _i, n in profile.shortlist}
        assert "Paneer Butter Masala" not in {n for _i, n in profile.shortlist}

        block = render_profile(profile)
        assert not leaks(block, [a.name, a.slug, "Paneer Butter Masala", "Chicken 65"])


async def test_a_stated_diet_filters_meat_on_real_postgres(pg):
    """The hard-constraint rule, against the real query planner."""
    async with pg() as db:
        a = await _tenant(db, SLUG_A, "PG Taste A", _A)
        diner = await get_or_create_diner(db, DINER)

        await record(
            db, diner_id=diner.id, node_key="veg", polarity=Polarity.likes,
            weight=1.0, restaurant_id=a.id, stated=True,
        )
        for key in ("spicy", "crispy", "hyderabadi"):
            for _ in range(3):
                await record(
                    db, diner_id=diner.id, node_key=key, polarity=Polarity.likes,
                    weight=2.0, restaurant_id=a.id,
                )
        await db.commit()

        profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=a.id)
        assert profile.diet is not None and profile.diet.key == "veg"
        assert "Chicken 65" not in {n for _i, n in profile.shortlist}


async def test_erasure_really_removes_the_rows(pg):
    async with pg() as db:
        a = await _tenant(db, SLUG_A, "PG Taste A", _A)
        diner = await get_or_create_diner(db, DINER)
        await record(
            db, diner_id=diner.id, node_key="paneer", polarity=Polarity.likes,
            weight=1.0, restaurant_id=a.id,
        )
        await db.commit()

        assert (
            await db.execute(
                select(DinerTasteEdge).where(DinerTasteEdge.diner_id == diner.id)
            )
        ).scalars().all()

        await consent.forget(db, DINER)
        assert (
            await db.execute(
                select(DinerTasteEdge).where(DinerTasteEdge.diner_id == diner.id)
            )
        ).scalars().all() == []
