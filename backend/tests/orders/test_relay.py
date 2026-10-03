"""Outbox relay: it must publish everything, lose nothing, and survive a dead broker.

The broker-down test is the one that justifies the whole outbox design. If a
publish failure could lose an event or block an order, there would be no reason
to pay for a table and a background loop instead of just publishing inline.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cart.service import CartService
from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE
from app.events.publisher import LogPublisher, PublishError
from app.events.relay import OutboxRelay
from app.models.outbox import OutboxEvent, OutboxStatus
from app.orders.service import OrderService

from tests.cart.conftest import DINER


class BrokenPublisher:
    """A broker that is down. Optionally recovers after N failures."""

    def __init__(self, recover_after: int | None = None) -> None:
        self.attempts = 0
        self.recover_after = recover_after
        self.published: list[tuple[str, str, dict]] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def publish(self, topic: str, key: str, envelope: dict) -> None:
        self.attempts += 1
        if self.recover_after is not None and self.attempts > self.recover_after:
            self.published.append((topic, key, envelope))
            return
        raise PublishError("broker unreachable")


@pytest.fixture
def sessions(db: AsyncSession):
    """A factory returning the test's single session.

    The relay wants a session factory; the fixture owns one session. Handing
    back the same session keeps everything in one SQLite in-memory database,
    which is the point.
    """

    class _Factory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return db

                async def __aexit__(self_inner, *exc):
                    return False

            return _Ctx()

    return _Factory()


async def _place(db, restaurant, menu, diner=DINER):
    carts = CartService(db)
    await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, diner, menu["butter_naan"].id, 2)
    return await OrderService(db).place_order(restaurant.id, diner)


async def test_a_pending_event_gets_published(sessions, db, restaurant, menu):
    order = await _place(db, restaurant, menu)
    publisher = LogPublisher()
    relay = OutboxRelay(sessions, publisher)

    assert await relay.drain_once() == 1
    assert len(publisher.published) == 1

    topic, key, envelope = publisher.published[0]
    assert topic == "nokvo.orders"
    assert key == str(restaurant.id), "partition key must be the restaurant"
    assert envelope["aggregate_id"] == order.code

    row = (await db.execute(select(OutboxEvent))).scalars().one()
    assert row.status is OutboxStatus.published
    assert row.published_at is not None


async def test_an_empty_outbox_is_a_no_op(sessions, db, restaurant):
    relay = OutboxRelay(sessions, LogPublisher())
    assert await relay.drain_once() == 0


async def test_a_published_event_is_not_published_twice(sessions, db, restaurant, menu):
    await _place(db, restaurant, menu)
    publisher = LogPublisher()
    relay = OutboxRelay(sessions, publisher)

    await relay.drain_once()
    await relay.drain_once()
    assert len(publisher.published) == 1


# ------------------------------------------------- the reason the outbox exists
async def test_a_dead_broker_loses_nothing(sessions, db, restaurant, menu):
    """The order succeeded; the event simply waits."""
    order = await _place(db, restaurant, menu)
    broken = BrokenPublisher()
    relay = OutboxRelay(sessions, broken)

    assert await relay.drain_once() == 0

    row = (await db.execute(select(OutboxEvent))).scalars().one()
    assert row.status is OutboxStatus.pending, "the event must still be queued"
    assert row.attempts == 1
    assert "unreachable" in row.last_error
    # And the order itself is untouched and real.
    assert order.code and order.total_paise == 46200 + DELIVERY_PLATFORM_FEE_PAISE


async def test_it_publishes_once_the_broker_returns(sessions, db, restaurant, menu):
    await _place(db, restaurant, menu)
    recovering = BrokenPublisher(recover_after=2)
    relay = OutboxRelay(sessions, recovering)

    assert await relay.drain_once() == 0  # attempt 1 fails
    assert await relay.drain_once() == 0  # attempt 2 fails
    assert await relay.drain_once() == 1  # broker is back

    row = (await db.execute(select(OutboxEvent))).scalars().one()
    assert row.status is OutboxStatus.published
    assert len(recovering.published) == 1


async def test_it_gives_up_after_max_attempts_without_deleting(
    sessions, db, restaurant, menu
):
    """A permanently unpublishable event stays as evidence, never disappears."""
    await _place(db, restaurant, menu)
    relay = OutboxRelay(sessions, BrokenPublisher(), max_attempts=3)

    for _ in range(3):
        await relay.drain_once()

    row = (await db.execute(select(OutboxEvent))).scalars().one()
    assert row.status is OutboxStatus.failed
    assert row.attempts == 3
    assert relay.failed_count == 1


async def test_a_failure_blocks_that_restaurants_remaining_events(
    sessions, db, restaurant, menu
):
    """Publishing past a failure would emit later events before earlier ones.

    That would defeat the partition key, whose only job is keeping one
    restaurant's events in order. Note this blocks the PARTITION, not the batch —
    `test_one_restaurants_failure_does_not_block_another` covers the other half.
    """
    carts = CartService(db)
    orders = OrderService(db)
    for _ in range(3):
        await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
        await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)

    assert (
        len((await db.execute(select(OutboxEvent))).scalars().all()) == 3
    )
    relay = OutboxRelay(sessions, BrokenPublisher())
    assert await relay.drain_once() == 0

    rows = (await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))).scalars().all()
    # Only the first was attempted; the rest were not touched.
    assert [r.attempts for r in rows] == [1, 0, 0]
    assert all(r.status is OutboxStatus.pending for r in rows)


async def test_events_drain_in_creation_order(sessions, db, restaurant, menu):
    carts = CartService(db)
    orders = OrderService(db)
    codes = []
    for _ in range(3):
        await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
        codes.append(
            (await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)).code
        )

    publisher = LogPublisher()
    relay = OutboxRelay(sessions, publisher)
    assert await relay.drain_once() == 3
    assert [e["aggregate_id"] for _t, _k, e in publisher.published] == codes


async def test_the_batch_size_is_respected(sessions, db, restaurant, menu):
    carts = CartService(db)
    orders = OrderService(db)
    for _ in range(5):
        await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
        await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)

    relay = OutboxRelay(sessions, LogPublisher(), batch_size=2)
    assert await relay.drain_once() == 2
    assert await relay.drain_once() == 2
    assert await relay.drain_once() == 1
    assert await relay.drain_once() == 0


class FailsOneRestaurant:
    """Publishing works for every restaurant except one."""

    def __init__(self, bad_key: str) -> None:
        self.bad_key = bad_key
        self.published: list[tuple[str, str]] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def publish(self, topic: str, key: str, envelope: dict) -> None:
        if key == self.bad_key:
            raise PublishError(f"restaurant {key} unreachable")
        self.published.append((key, envelope["aggregate_id"]))


# --------------------------------------------------- multi-tenant isolation
async def test_one_restaurants_failure_does_not_block_another(
    sessions, db, restaurant, other_restaurant, menu, other_menu
):
    """Tenant isolation in the relay.

    The first implementation stopped the whole batch on any failure, to preserve
    ordering. It preserved GLOBAL ordering, which was never required, and the
    cost was that one restaurant's broker problem stalled every other restaurant
    on the platform. Ordering only has to hold per partition key.
    """
    carts, orders = CartService(db), OrderService(db)

    # Restaurant A queues first, so it is ahead of B in the outbox.
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)
    await carts.add_item(
        other_restaurant.id, DINER, other_menu["chicken_biryani"].id, 1
    )
    await orders.place_order(other_restaurant.id, DINER, allow_below_minimum=True)

    publisher = FailsOneRestaurant(bad_key=str(restaurant.id))
    relay = OutboxRelay(sessions, publisher)

    assert await relay.drain_once() == 1, "B should publish even though A cannot"

    rows = (
        await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))
    ).scalars().all()
    by_key = {r.partition_key: r for r in rows}
    assert by_key[str(restaurant.id)].status is OutboxStatus.pending
    assert by_key[str(other_restaurant.id)].status is OutboxStatus.published
    assert [k for k, _ in publisher.published] == [str(other_restaurant.id)]


async def test_a_blocked_restaurant_keeps_its_own_events_in_order(
    sessions, db, restaurant, other_restaurant, menu, other_menu
):
    """Isolation must not cost per-restaurant ordering.

    A's second event must NOT jump ahead of its stuck first one, even though the
    relay carries on with B.
    """
    carts, orders = CartService(db), OrderService(db)
    for _ in range(2):
        await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
        await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)
    await carts.add_item(
        other_restaurant.id, DINER, other_menu["chicken_biryani"].id, 1
    )
    await orders.place_order(other_restaurant.id, DINER, allow_below_minimum=True)

    publisher = FailsOneRestaurant(bad_key=str(restaurant.id))
    relay = OutboxRelay(sessions, publisher)
    await relay.drain_once()

    rows = (
        await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))
    ).scalars().all()
    a_events = [r for r in rows if r.partition_key == str(restaurant.id)]
    # First attempted and failed; second never touched, so it cannot overtake.
    assert [r.attempts for r in a_events] == [1, 0]
    assert all(r.status is OutboxStatus.pending for r in a_events)
