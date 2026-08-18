"""Multi-relay concurrency, against real Postgres.

The advisory lock in `OutboxRelay._owns` is a no-op on SQLite, so the offline
suite cannot test it at all — it would pass for the wrong reason. These run
against Azure Postgres with two genuinely separate sessions, which is what two
relay replicas actually are, and skip without `DATABASE_URL`.

The property under test is subtle enough to be worth stating plainly: `FOR
UPDATE SKIP LOCKED` already prevents two relays publishing the same row. What it
does not prevent is relay A publishing a restaurant's event 1 while relay B
publishes that same restaurant's event 2 — different rows, same stream, arriving
out of order. That is what breaks a kitchen display, and what the advisory lock
exists for.

**Do not run these with a live relay pointed at the same database.** A running
API drains the outbox on its own schedule and will race the probe rows, so
`drain_once()` here can legitimately return 0 because the real relay already
took the work. That is the lock behaving correctly across processes — and it
makes the assertions nondeterministic, so the guard below turns it into a clear
skip rather than a confusing failure.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.events.publisher import PublishError
from app.events.relay import OutboxRelay
from app.models.outbox import OutboxEvent, OutboxStatus

DATABASE_URL = os.environ.get("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith("postgresql"),
    reason="advisory locks need Postgres; set DATABASE_URL",
)


def _relay_is_running() -> bool:
    """Is something already draining this outbox? Then these tests cannot be sound."""
    import subprocess

    try:
        out = subprocess.run(
            ["pgrep", "-f", "uvicorn app.main:app"],
            capture_output=True, text=True, timeout=5,
        )
        return bool(out.stdout.strip())
    except Exception:  # noqa: BLE001 — pgrep missing is not a test failure
        return False

PROBE_TYPE = "pgtest.relay.probe"
# Real restaurant rows, created and dropped by the fixture. They have to be real
# because `outbox_events.restaurant_id` is a foreign key, and because a NULL
# restaurant collapses every probe event onto the single partition key "none" —
# which silently turns the cross-restaurant test into a same-restaurant one.
PROBE_SLUG_A = "pgtest_relay_a"
PROBE_SLUG_B = "pgtest_relay_b"


class RecordingPublisher:
    """Records what it published, optionally pausing to widen the race window."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.published: list[tuple[str, str]] = []

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def publish(self, topic: str, key: str, envelope: dict) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)
        self.published.append((key, envelope["aggregate_id"]))


@pytest.fixture
async def pg():
    """Engine, factory, and two throwaway restaurants — all cleaned up after."""
    if _relay_is_running():
        pytest.skip(
            "a live relay is draining this outbox; stop the API before running "
            "the multi-relay tests or they race it"
        )
    from app.models.restaurant import Restaurant

    engine = create_async_engine(DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    ids: dict[str, int] = {}
    async with factory() as session:
        for slug in (PROBE_SLUG_A, PROBE_SLUG_B):
            row = Restaurant(slug=slug, name=slug, tax_rate=0, min_order_paise=0)
            session.add(row)
            await session.commit()
            await session.refresh(row)
            ids[slug] = row.id
    try:
        yield factory, ids
    finally:
        async with factory() as session:
            await session.execute(
                text("DELETE FROM outbox_events WHERE event_type = :t"),
                {"t": PROBE_TYPE},
            )
            await session.execute(
                text("DELETE FROM restaurants WHERE slug IN (:a, :b)"),
                {"a": PROBE_SLUG_A, "b": PROBE_SLUG_B},
            )
            await session.commit()
        await engine.dispose()


async def _seed(factory, restaurant_id: int, count: int) -> list[str]:
    """Queue `count` pending events for one real restaurant, in order."""
    codes = []
    async with factory() as session:
        for index in range(count):
            code = f"PROBE-{restaurant_id}-{index}"
            session.add(
                OutboxEvent(
                    event_id=uuid.uuid4(),
                    event_type=PROBE_TYPE,
                    restaurant_id=restaurant_id,
                    aggregate_type="order",
                    aggregate_id=code,
                    payload={"probe": True, "seq": index},
                )
            )
            codes.append(code)
        await session.commit()
    return codes


async def test_two_relays_do_not_both_drain_one_restaurant(pg):
    """The core guarantee: concurrent relays serialise per restaurant."""
    pg, ids = pg
    rid = ids[PROBE_SLUG_A]
    await _seed(pg, rid, 4)

    slow = RecordingPublisher(delay=0.25)
    fast = RecordingPublisher()
    relay_one = OutboxRelay(pg, slow, batch_size=10)
    relay_two = OutboxRelay(pg, fast, batch_size=10)

    # Both start at once. One takes the advisory lock; the other must find the
    # restaurant owned and publish nothing rather than interleaving.
    first, second = await asyncio.gather(
        relay_one.drain_once(), relay_two.drain_once()
    )

    assert {first, second} == {4, 0}, (
        f"exactly one relay may drain the restaurant, got {first} and {second}"
    )
    winner = slow.published if first else fast.published
    loser = fast.published if first else slow.published
    assert len(winner) == 4 and loser == []

    # And the winner published in queue order.
    assert [code for _key, code in winner] == [f"PROBE-{rid}-{i}" for i in range(4)]


async def test_every_event_is_published_exactly_once(pg):
    pg, ids = pg
    await _seed(pg, ids[PROBE_SLUG_A], 6)

    publishers = [RecordingPublisher(delay=0.05) for _ in range(3)]
    relays = [OutboxRelay(pg, p, batch_size=10) for p in publishers]
    await asyncio.gather(*(r.drain_once() for r in relays))

    everything = [code for p in publishers for _key, code in p.published]
    assert len(everything) == len(set(everything)) == 6, (
        f"expected 6 distinct publishes, got {everything}"
    )

    async with pg() as session:
        pending = (
            await session.execute(
                select(OutboxEvent).where(
                    OutboxEvent.event_type == PROBE_TYPE,
                    OutboxEvent.status == OutboxStatus.pending,
                )
            )
        ).scalars().all()
    assert pending == [], "every probe event should be published"


async def test_relays_still_parallelise_across_restaurants(pg):
    """Serialising within a restaurant must not serialise the whole platform.

    Two DIFFERENT restaurants, so two different advisory locks and two different
    partition keys. An earlier version of this test used NULL restaurant ids,
    which collapse to the single key "none" — it passed while testing nothing.
    """
    pg, ids = pg
    await _seed(pg, ids[PROBE_SLUG_A], 2)
    await _seed(pg, ids[PROBE_SLUG_B], 2)

    one = RecordingPublisher(delay=0.1)
    two = RecordingPublisher(delay=0.1)
    results = await asyncio.gather(
        OutboxRelay(pg, one, batch_size=10).drain_once(),
        OutboxRelay(pg, two, batch_size=10).drain_once(),
    )
    assert sum(results) == 4, "all four events should go out"

    async with pg() as session:
        pending = (
            await session.execute(
                select(OutboxEvent).where(
                    OutboxEvent.event_type == PROBE_TYPE,
                    OutboxEvent.status == OutboxStatus.pending,
                )
            )
        ).scalars().all()
    assert pending == []


async def test_the_lock_releases_when_the_transaction_ends(pg):
    """`_xact_` locks free on commit, so a later tick is never starved.

    A relay that held a lock past its transaction would stall that restaurant
    forever, and there is no unlock call anywhere to prove it does not.
    """
    pg, ids = pg
    await _seed(pg, ids[PROBE_SLUG_A], 2)

    first = RecordingPublisher()
    assert await OutboxRelay(pg, first, batch_size=1).drain_once() == 1

    # A second, independent relay must be able to take the same restaurant now.
    second = RecordingPublisher()
    assert await OutboxRelay(pg, second, batch_size=1).drain_once() == 1
    assert len(first.published) == len(second.published) == 1


async def test_a_failing_relay_releases_its_lock(pg):
    """Rollback frees the lock too, or a crash would wedge a restaurant."""
    pg, ids = pg
    await _seed(pg, ids[PROBE_SLUG_A], 1)

    class Broken(RecordingPublisher):
        async def publish(self, topic, key, envelope):  # noqa: ANN001
            raise PublishError("down")

    assert await OutboxRelay(pg, Broken(), batch_size=10).drain_once() == 0

    healthy = RecordingPublisher()
    assert await OutboxRelay(pg, healthy, batch_size=10).drain_once() == 1


async def test_a_held_lock_blocks_the_same_restaurant_and_only_that_one(pg):
    """Direct test of the lock's semantics, with no relay involved.

    `test_relays_still_parallelise_across_restaurants` asserts all four events
    go out, which one relay could achieve alone — it does not actually prove
    two restaurants can be worked at the same time. This does: hold A's lock in
    an open transaction and show that A is refused while B is granted.
    """
    pg, ids = pg
    a, b = ids[PROBE_SLUG_A], ids[PROBE_SLUG_B]
    relay = OutboxRelay(pg, RecordingPublisher())

    async with pg() as holder:
        assert await relay._owns(holder, str(a)) is True

        # A different connection — what a second replica is.
        async with pg() as other:
            assert await relay._owns(other, str(a)) is False, (
                "a second relay must not take a restaurant already being drained"
            )
            assert await relay._owns(other, str(b)) is True, (
                "a different restaurant must remain available — otherwise the "
                "lock serialises the whole platform instead of one tenant"
            )
        await holder.rollback()

    # Once the holder's transaction ends, A is free again.
    async with pg() as after:
        assert await relay._owns(after, str(a)) is True
        await after.rollback()


async def test_the_lock_is_namespaced(pg):
    """Our locks must not collide with any other advisory-lock user.

    Two-argument `pg_try_advisory_xact_lock(ns, key)` occupies a different
    keyspace from the one-argument form, so an unrelated component locking on a
    bare restaurant id cannot accidentally block the relay.
    """
    pg, ids = pg
    a = ids[PROBE_SLUG_A]
    relay = OutboxRelay(pg, RecordingPublisher())

    async with pg() as squatter:
        # Someone else takes the single-argument lock on the same integer.
        await squatter.execute(
            text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": a}
        )
        async with pg() as ours:
            assert await relay._owns(ours, str(a)) is True, (
                "an unrelated single-arg lock on the same id must not block us"
            )
            await ours.rollback()
        await squatter.rollback()
