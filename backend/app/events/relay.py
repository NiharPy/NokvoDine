"""Outbox relay — drains pending events to Event Hubs.

Runs as an asyncio task inside the API process (started in `main.py`'s
lifespan). Not a separate service yet: one deployable is easier to operate, and
the relay is a loop over a table rather than something needing its own scaling
story. Moving it out later is a deployment change, because it shares nothing
with the request path except the database.

Four properties, each bought deliberately:

**A second replica must not double-publish.** `SELECT ... FOR UPDATE SKIP
LOCKED` lets N relays share the queue — each claims rows the others cannot see
for the duration of the transaction. The same reasoning as the cart's partial
unique index: correctness against concurrency belongs in the database, not in
application coordination.

**One restaurant's events must not be reordered by concurrent relays.** The row
lock above is not enough on its own: it stops two relays taking the same *row*,
not two relays taking *different rows of the same restaurant*, and relay A
publishing event 1 while relay B publishes event 2 reorders that restaurant's
stream. A per-restaurant transaction-scoped advisory lock (`_owns`) makes the
unit of concurrency the restaurant rather than the row, so relays parallelise
across restaurants and serialise within one.

**One restaurant's failure must not block another.** A publish failure blocks
that partition key only. This began life as a global "stop the batch", which
preserved an ordering nobody needed and let one restaurant's broker problem
stall the whole platform.

**A publish failure must not lose the event.** Rows stay `pending` and are
retried on the next tick with backoff. After `max_attempts` a row goes `failed`
rather than being deleted — an event that could not be published is evidence,
and dropping it silently would make a gap in the stream invisible.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import (
    OUTBOX_PENDING,
    beat,
    capture_loop_error,
    due,
    register_loop,
)
from app.events.publisher import ORDERS_TOPIC, Publisher, PublishError
from app.models.outbox import OutboxEvent, OutboxStatus

log = logging.getLogger("nokvo.events.relay")


class OutboxRelay:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        publisher: Publisher,
        *,
        topic: str = ORDERS_TOPIC,
        batch_size: int = 50,
        idle_seconds: float = 2.0,
        max_attempts: int = 8,
    ) -> None:
        self._sessions = session_factory
        self._publisher = publisher
        self._topic = topic
        self._batch = batch_size
        self._idle = idle_seconds
        self._max_attempts = max_attempts
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        # Counters, so the loop's health is observable without log spelunking.
        self.published_count = 0
        self.failed_count = 0
        # How often another relay already owned a restaurant we looked at.
        # Healthy under multi-replica load; a persistently high number against
        # a stalled published_count means a relay is holding locks too long.
        self.contended_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self._publisher.start()
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("relay", 30.0)
        self._task = asyncio.create_task(self._run(), name="outbox-relay")
        log.info("outbox relay started (topic=%s)", self._topic)

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self._publisher.stop()
        log.info(
            "outbox relay stopped (published=%d failed=%d)",
            self.published_count,
            self.failed_count,
        )

    # A namespace for our advisory locks so they cannot collide with any other
    # use of the same integer keyspace in this database.
    LOCK_NAMESPACE = 0x4E4B564F & 0x7FFFFFFF  # "NKVO", clamped to int4

    async def _owns(self, db, partition_key: str) -> bool:
        """Claim this restaurant for the current transaction.

        `FOR UPDATE SKIP LOCKED` already stops two relays taking the same ROW.
        It does not stop them taking *different rows of the same restaurant* —
        relay A publishing event 1 while relay B publishes event 2 reorders that
        restaurant's stream, which is precisely what the partition key exists to
        prevent. A transaction-scoped advisory lock keyed on the restaurant makes
        the unit of concurrency the restaurant rather than the row.

        `pg_try_advisory_xact_lock` and not the blocking form: a relay that
        cannot get the lock should move on to other restaurants immediately, not
        wait. And "_xact_" because the lock releases on commit or rollback —
        there is no unlock path to forget, and a crashed relay frees its locks
        when its connection dies.

        Non-Postgres backends have no advisory locks. The offline suite runs on
        SQLite with a single relay, where the row lock is already sufficient, so
        this returns True there rather than pretending to coordinate.
        """
        bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
        dialect = getattr(getattr(bind, "dialect", None), "name", None)
        if dialect != "postgresql":
            return True

        try:
            key = int(partition_key)
        except (TypeError, ValueError):
            key = 0  # events with no restaurant share one lock; there are few
        got = (
            await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
                {"ns": self.LOCK_NAMESPACE, "key": key},
            )
        ).scalar()
        return bool(got)

    # ------------------------------------------------------------------ loop
    async def _run(self) -> None:
        backoff = self._idle
        while not self._stopping.is_set():
            try:
                sent = await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("relay tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("relay", exc)
                sent = 0
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("relay")

            if sent:
                backoff = self._idle  # work available: keep going promptly
                continue
            # Idle backoff, capped. Nothing to publish is the common case and
            # should not mean a query every 2 seconds forever.
            await asyncio.sleep(min(backoff, 30.0))
            backoff = min(backoff * 1.5, 30.0)

    async def drain_once(self) -> int:
        """Publish one batch. Returns how many rows went out.

        Public so tests can drive the relay deterministically instead of racing
        a background loop.
        """
        async with self._sessions() as db:
            rows = (
                (
                    await db.execute(
                        select(OutboxEvent)
                        .where(OutboxEvent.status == OutboxStatus.pending)
                        .order_by(OutboxEvent.id)
                        .limit(self._batch)
                        .with_for_update(skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            # ⚠️ BEFORE THE EARLY RETURN, SO AN EMPTY QUEUE SETS THE GAUGE TO
            # ZERO. Measuring only on a tick that found work would leave the
            # last backlog's value pinned on the dashboard forever after the
            # backlog cleared — a gauge that can rise and never fall is worse
            # than no gauge, because it trains everyone to ignore it.
            #
            # `ix_outbox_pending` is partial on `status = 'pending'`, so this
            # is an index-only scan of the backlog itself, not of the table.
            # `due` throttles it to the scrape interval; see its docstring.
            if due("outbox_pending"):
                OUTBOX_PENDING.set(
                    await db.scalar(
                        select(func.count())
                        .select_from(OutboxEvent)
                        .where(OutboxEvent.status == OutboxStatus.pending)
                    )
                    or 0
                )
            if not rows:
                return 0

            sent = 0
            # Restaurants whose publish just failed. Their remaining events are
            # skipped this tick so that restaurant's ordering survives, while
            # every OTHER restaurant keeps flowing.
            #
            # This started as a global "stop the batch on first failure", which
            # preserved ordering and also meant one restaurant's broker problem
            # stalled every other restaurant on the platform — a tenant
            # isolation failure in a multi-tenant product. Ordering only ever
            # needed to hold within a partition key, which is what this does.
            blocked: set[str] = set()
            # Restaurants this relay owns for the duration of this transaction.
            # See `_owns` — without it, two relays publish one restaurant's
            # events concurrently and can reorder them.
            owned: dict[str, bool] = {}

            for row in rows:
                if row.partition_key in blocked:
                    continue
                if row.partition_key not in owned:
                    owned[row.partition_key] = await self._owns(db, row.partition_key)
                if not owned[row.partition_key]:
                    # Another relay is draining this restaurant. Leave its rows
                    # pending; they are picked up on a later tick, in order.
                    self.contended_count += 1
                    continue
                try:
                    await self._publisher.publish(
                        self._topic, row.partition_key, row.envelope()
                    )
                except PublishError as exc:
                    row.attempts += 1
                    row.last_error = str(exc)[:500]
                    if row.attempts >= self._max_attempts:
                        # Kept, not deleted. A missing event should be findable.
                        row.status = OutboxStatus.failed
                        self.failed_count += 1
                        log.error(
                            "outbox %s giving up after %d attempts: %s",
                            row.event_id, row.attempts, exc,
                        )
                    else:
                        log.warning(
                            "outbox %s publish failed (attempt %d): %s",
                            row.event_id, row.attempts, exc,
                        )
                    # Block only THIS restaurant. Publishing its later events
                    # now would reorder them, which is exactly what the
                    # partition key exists to prevent — but other restaurants
                    # are unaffected and must keep moving.
                    blocked.add(row.partition_key)
                    continue

                row.status = OutboxStatus.published
                row.published_at = datetime.now(UTC)
                self.published_count += 1
                sent += 1

            await db.commit()
            return sent
