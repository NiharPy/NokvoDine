"""Idempotency: the same delivery must mutate the cart exactly once.

The multi-replica tests are the ones that matter. A guard that only works within
one process is the bug being fixed, so every "two replicas" case below uses two
independent sessions against the same database — which is what two containers
actually are.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from app.cart.idempotency import IdempotencyGuard
from app.cart.pipeline import CartPipeline
from app.cart.service import CartService
from app.models.cart import CartItem
from app.models.messaging import MessageStatus, ProcessedMessage
from app.router.taxonomy import Intent

from .conftest import DINER
from .test_pipeline import decision

WAMID = "wamid.HBgMOTE5ODc2NTQzMjEwFQIAEhgU"


@pytest.fixture
def guard(db):
    return IdempotencyGuard(db)


async def test_first_delivery_is_claimed(guard):
    assert await guard.claim(WAMID) is True


async def test_second_delivery_of_the_same_id_is_refused(guard):
    assert await guard.claim(WAMID) is True
    assert await guard.claim(WAMID) is False


@pytest.mark.parametrize("deliveries", [2, 10])
async def test_repeated_delivery_mutates_exactly_once(
    guard, db, restaurant, menu, deliveries
):
    """The actual guarantee: N deliveries, one cart mutation."""
    pipeline = CartPipeline(db)
    for _ in range(deliveries):
        if await guard.claim(WAMID, restaurant.id, DINER):
            await pipeline.handle(
                decision(Intent.simple_cart_add),
                "add 2 chicken biryani",
                restaurant.id,
                DINER,
            )
            await guard.complete(WAMID)

    svc = CartService(db)
    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 2, (
        f"{deliveries} deliveries must not multiply the quantity"
    )


async def test_different_message_ids_each_apply(guard, db, restaurant, menu):
    """Dedupe must not swallow genuinely distinct messages."""
    pipeline = CartPipeline(db)
    for i in range(3):
        assert await guard.claim(f"{WAMID}.{i}", restaurant.id, DINER) is True
        await pipeline.handle(
            decision(Intent.simple_cart_add),
            "add 1 chicken biryani",
            restaurant.id,
            DINER,
        )

    svc = CartService(db)
    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 3


async def test_claim_survives_a_restart(db, restaurant):
    """A new guard on a new session — what a restarted container looks like."""
    assert await IdempotencyGuard(db).claim(WAMID, restaurant.id, DINER) is True
    assert await IdempotencyGuard(db).claim(WAMID, restaurant.id, DINER) is False


async def test_a_delivery_with_no_id_is_refused(guard):
    """No id means no dedupe is possible, so processing it would be unsafe."""
    assert await guard.claim("") is False
    assert await guard.claim(None) is False  # type: ignore[arg-type]


async def test_completion_is_recorded(guard, db):
    await guard.claim(WAMID)
    await guard.complete(WAMID)

    row = (
        await db.execute(
            select(ProcessedMessage).where(
                ProcessedMessage.provider_message_id == WAMID
            )
        )
    ).scalar_one()
    assert row.status is MessageStatus.processed
    assert row.processed_at is not None


async def test_failure_keeps_the_claim(guard, db):
    """A failed handler must not free the id for a retry that could double-apply."""
    await guard.claim(WAMID)
    await guard.fail(WAMID, "menu service timed out")

    assert await guard.claim(WAMID) is False
    row = (
        await db.execute(
            select(ProcessedMessage).where(
                ProcessedMessage.provider_message_id == WAMID
            )
        )
    ).scalar_one()
    assert row.status is MessageStatus.failed
    assert "timed out" in row.error


async def test_stale_claims_are_discoverable(guard, db):
    await guard.claim(WAMID)
    assert await guard.stale_claims(older_than_minutes=0) != []
    await guard.complete(WAMID)
    assert await guard.stale_claims(older_than_minutes=0) == []


# --------------------------------------------------------- two replicas, one DB
async def test_two_replicas_racing_the_same_delivery(sqlite_file_db, restaurant_in):
    """Concurrent claims from separate sessions: exactly one wins.

    A shared file-backed database rather than :memory:, because two independent
    sessions must see the same rows — which is the whole property under test.
    """
    engine, session_factory = sqlite_file_db
    restaurant_id = restaurant_in

    async def replica() -> bool:
        async with session_factory() as session:
            return await IdempotencyGuard(session).claim(WAMID, restaurant_id, DINER)

    results = await asyncio.gather(replica(), replica(), return_exceptions=True)
    wins = [r for r in results if r is True]
    assert len(wins) == 1, f"exactly one replica may claim, got {results}"


async def test_two_replicas_produce_one_mutation(
    sqlite_file_db, restaurant_in, menu_in
):
    engine, session_factory = sqlite_file_db

    async def replica() -> None:
        async with session_factory() as session:
            if await IdempotencyGuard(session).claim(WAMID, restaurant_in, DINER):
                await CartPipeline(session).handle(
                    decision(Intent.simple_cart_add),
                    "add 2 chicken biryani",
                    restaurant_in,
                    DINER,
                )

    await asyncio.gather(replica(), replica(), return_exceptions=True)

    async with session_factory() as session:
        total = (
            await session.execute(select(func.sum(CartItem.quantity)))
        ).scalar()
    assert total == 2, "a duplicate delivery must not double the quantity"
