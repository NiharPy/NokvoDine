"""The same invariants, against the real Postgres.

The rest of the cart suite runs on SQLite so it stays offline. That is only
honest if the constructs it relies on behave identically on the database that
actually serves traffic — a partial unique index in particular is dialect
specific, and a suite that silently tested nothing would be worse than no suite.

Skipped without `DATABASE_URL`. Every row it writes is namespaced with a
`pgtest_` prefix and removed in a finally block, so it is safe against the shared
development database.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

DATABASE_URL = os.environ.get("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith("postgresql"),
    reason="needs DATABASE_URL pointing at Postgres",
)

DINER = "pgtest_919999999999"
WAMID = "pgtest_wamid_constraints"


@pytest.fixture
async def pg():
    engine = create_async_engine(DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        try:
            yield session
        finally:
            await session.rollback()
            await session.execute(
                text("DELETE FROM carts WHERE diner_wa_id = :d"), {"d": DINER}
            )
            await session.execute(
                text("DELETE FROM processed_messages WHERE provider_message_id = :m"),
                {"m": WAMID},
            )
            await session.commit()
    await engine.dispose()


async def _ids(session) -> tuple[int, int]:
    rid = (await session.execute(text("SELECT id FROM restaurants LIMIT 1"))).scalar()
    mid = (
        await session.execute(
            text("SELECT id FROM menu_items WHERE restaurant_id = :r LIMIT 1"),
            {"r": rid},
        )
    ).scalar()
    if rid is None or mid is None:
        pytest.skip("development database has no seeded restaurant/menu")
    return rid, mid


async def _new_cart(session, rid: int, status: str = "active") -> int:
    return (
        await session.execute(
            text(
                "INSERT INTO carts (restaurant_id, diner_wa_id, status, currency,"
                " created_at, updated_at) VALUES (:r, :d, :s, 'INR', now(), now())"
                " RETURNING id"
            ),
            {"r": rid, "d": DINER, "s": status},
        )
    ).scalar()


async def test_partial_unique_index_allows_one_active_cart(pg):
    rid, _ = await _ids(pg)
    await _new_cart(pg, rid)
    await pg.commit()

    with pytest.raises(IntegrityError):
        await _new_cart(pg, rid)
        await pg.commit()
    await pg.rollback()


async def test_a_closed_cart_does_not_block_a_new_one(pg):
    """The index is partial for this reason: checkout must not lock the diner out."""
    rid, _ = await _ids(pg)
    await _new_cart(pg, rid, status="ordered")
    await _new_cart(pg, rid, status="active")
    await pg.commit()  # must not raise


async def test_quantity_check_constraint(pg):
    rid, mid = await _ids(pg)
    cart_id = await _new_cart(pg, rid)
    await pg.commit()

    with pytest.raises(IntegrityError):
        await pg.execute(
            text(
                "INSERT INTO cart_items (cart_id, menu_item_id, quantity,"
                " unit_price_paise, variant_key, customizations, created_at,"
                " updated_at) VALUES (:c, :m, 0, 100, '', '{}', now(), now())"
            ),
            {"c": cart_id, "m": mid},
        )
        await pg.commit()
    await pg.rollback()


async def test_duplicate_cart_line_is_rejected_but_variants_are_not(pg):
    rid, mid = await _ids(pg)
    cart_id = await _new_cart(pg, rid)
    insert = text(
        "INSERT INTO cart_items (cart_id, menu_item_id, quantity,"
        " unit_price_paise, variant_key, customizations, created_at, updated_at)"
        " VALUES (:c, :m, 1, 100, :v, '{}', now(), now())"
    )
    await pg.execute(insert, {"c": cart_id, "m": mid, "v": ""})
    await pg.commit()

    with pytest.raises(IntegrityError):
        await pg.execute(insert, {"c": cart_id, "m": mid, "v": ""})
        await pg.commit()
    await pg.rollback()

    # A different variant is a different line, and must still be insertable.
    await pg.execute(insert, {"c": cart_id, "m": mid, "v": "spice=hot"})
    await pg.commit()


async def test_processed_message_id_is_unique(pg):
    insert = text(
        "INSERT INTO processed_messages (provider_message_id, status, received_at)"
        " VALUES (:m, 'received', now())"
    )
    await pg.execute(insert, {"m": WAMID})
    await pg.commit()

    with pytest.raises(IntegrityError):
        await pg.execute(insert, {"m": WAMID})
        await pg.commit()
    await pg.rollback()


async def test_menu_item_in_a_live_cart_cannot_be_deleted(pg):
    """ON DELETE RESTRICT. An unfulfillable cart line is worse than a failed delete."""
    rid, mid = await _ids(pg)
    cart_id = await _new_cart(pg, rid)
    await pg.execute(
        text(
            "INSERT INTO cart_items (cart_id, menu_item_id, quantity,"
            " unit_price_paise, variant_key, customizations, created_at, updated_at)"
            " VALUES (:c, :m, 1, 100, '', '{}', now(), now())"
        ),
        {"c": cart_id, "m": mid},
    )
    await pg.commit()

    with pytest.raises(IntegrityError):
        await pg.execute(text("DELETE FROM menu_items WHERE id = :m"), {"m": mid})
        await pg.commit()
    await pg.rollback()


async def test_service_and_pipeline_work_against_postgres(pg):
    """Not just constraints — the actual layer, on the actual database."""
    from app.cart.pipeline import CartPipeline, Effect
    from app.cart.service import CartService
    from app.router.taxonomy import Intent

    from .test_pipeline import decision

    rid, mid = await _ids(pg)
    service = CartService(pg)
    pipeline = CartPipeline(pg)

    await service.add_item(rid, DINER, mid, 3)
    out = await pipeline.handle(
        decision(Intent.simple_cart_update), "make it one", rid, DINER
    )
    assert out.effect is Effect.mutated

    cart = await service.get_cart(rid, DINER)
    assert cart.items[0].quantity == 1
    totals = await service.calculate_totals(cart, rid)
    assert isinstance(totals.total_paise, int)
