"""Nothing rots silently.

The problem, from production data on 2026-08-19:

    new         n=4   oldest = 22.8h     ← nobody accepted, nobody noticed
    preparing   n=1   oldest = 12.1h     ← started cooking, never finished

Four orders sat unacknowledged for most of a day. The diner was told nothing.
No part of the system would ever have noticed, because nothing was watching.

THE AUTO-CANCEL, AND WHY IT IS FENCED THE WAY IT IS

Auto-cancel on breach was chosen over escalation (2026-08-19). It is the riskier
of the two: a merely busy kitchen has genuine orders destroyed by a timer, and
the timeout becomes a business-critical number that will be wrong for someone.
Four guards make it as safe as a timer can be, and each is load-bearing:

  1. **Only an order still at `new`.** `accepted_at IS NULL` is checked as well
     as the status, so an order the restaurant ever took responsibility for is
     unreachable from here. The sweeper cannot touch food that is cooking.

  2. **The timeout is per restaurant.** `acceptance_sla_minutes` defaults to a
     generous 20. One global constant would impose a service level on kitchens
     that never agreed to it.

  3. **A warning always precedes a cancellation.** At half-time the diner is
     told it is running late, and `sla_warned_at` makes that exactly-once. An
     order vanishing on a timer with no prior word is the failure mode that
     turns a delay into a complaint.

  4. **One sweeper per restaurant at a time**, via the same transaction-scoped
     advisory lock `OutboxRelay._owns` uses. Two API replicas must not both
     cancel the same order, and must not interleave warnings.

`cancelled_by = system` is queryable on purpose. How often this fires is a
number someone should look at: if it is high, the timeout is wrong, and that
should be visible as data rather than inferred from complaints.

Orders stuck in `preparing` are FLAGGED AND NEVER TOUCHED. The kitchen has
committed; only a human can decide what happened to real food.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.models.order import CancelledBy, Order, OrderStatus
from app.models.restaurant import Restaurant
from app.orders import notify

log = logging.getLogger("nokvo.orders.sla")

# Namespaced like the relay's, and a DIFFERENT namespace so the two locks cannot
# collide on the same restaurant id.
LOCK_NAMESPACE = 0x4E4B5301 & 0x7FFFFFFF

# How long past the SLA an order may sit in `preparing` before it is called
# stuck. A multiple of the restaurant's own prep time, not a constant.
STUCK_PREP_MULTIPLE = 3


class SLASweeper:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        *,
        interval_seconds: float = 60.0,
        batch_size: int = 100,
    ) -> None:
        self._sessions = session_factory
        self._interval = interval_seconds
        self._batch = batch_size
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.warned_count = 0
        self.cancelled_count = 0
        self.stuck_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("sla_sweeper", self._interval)
        self._task = asyncio.create_task(self._run(), name="sla-sweeper")
        log.info("SLA sweeper started (every %.0fs)", self._interval)

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        log.info(
            "SLA sweeper stopped (warned=%d auto-cancelled=%d stuck=%d)",
            self.warned_count, self.cancelled_count, self.stuck_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("SLA sweep failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("sla_sweeper", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("sla_sweeper")

            await asyncio.sleep(self._interval)

    async def _owns(self, db, restaurant_id: int) -> bool:
        """Claim this restaurant for the current transaction.

        Same reasoning as `OutboxRelay._owns`: without it two replicas can both
        decide the same order has breached and both act on it. Non-Postgres
        backends have no advisory locks, and the offline suite runs one sweeper,
        where the row lock already suffices.
        """
        bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
            return True
        got = (
            await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
                {"ns": LOCK_NAMESPACE, "key": int(restaurant_id)},
            )
        ).scalar()
        return bool(got)

    # ------------------------------------------------------------------ work
    async def sweep_once(self) -> dict[str, int]:
        """One pass. Returns what it did, so tests can drive it deterministically."""
        result = {"warned": 0, "cancelled": 0, "stuck": 0}
        now = datetime.now(UTC)

        async with self._sessions() as db:
            # GUARD 1, in the query itself rather than in a later branch: an
            # order the restaurant ever accepted cannot be selected here at all.
            rows = (
                (
                    await db.execute(
                        select(Order, Restaurant)
                        .join(Restaurant, Restaurant.id == Order.restaurant_id)
                        .where(
                            Order.status == OrderStatus.new,
                            Order.accepted_at.is_(None),
                            Order.is_demo.is_(False),
                        )
                        .order_by(Order.created_at)
                        .limit(self._batch)
                        .with_for_update(skip_locked=True, of=Order)
                    )
                )
                .all()
            )

            owned: dict[int, bool] = {}
            for order, restaurant in rows:
                if restaurant.id not in owned:
                    owned[restaurant.id] = await self._owns(db, restaurant.id)
                if not owned[restaurant.id]:
                    continue

                sla = timedelta(minutes=restaurant.acceptance_sla_minutes)
                age = now - _aware(order.created_at)

                if age >= sla:
                    self._auto_cancel(db, order, restaurant)
                    result["cancelled"] += 1
                    self.cancelled_count += 1
                elif age >= sla / 2 and order.sla_warned_at is None:
                    # GUARD 3. Exactly once, because `sla_warned_at` is set here
                    # and this branch requires it to be NULL.
                    db.add(notify.slow_order_warning(order, restaurant.name))
                    order.sla_warned_at = now
                    result["warned"] += 1
                    self.warned_count += 1

            result["stuck"] = await self._flag_stuck(db, now)
            await db.commit()

        if any(result.values()):
            log.info(
                "SLA sweep: warned=%d auto-cancelled=%d stuck=%d",
                result["warned"], result["cancelled"], result["stuck"],
            )
        return result

    def _auto_cancel(self, db, order: Order, restaurant: Restaurant) -> None:
        """Cancel an order nobody acknowledged, and say why.

        Deliberately not routed through `OrderService.set_status()`: this needs
        to stamp `cancelled_by` and the reason as part of the same write, and the
        sweeper is already inside a transaction holding row locks. The outbox
        event and the notification are still written here, so the cancellation
        looks identical downstream to any other.
        """
        from app.models.outbox import OutboxEvent
        from app.orders.events import order_cancelled

        order.status = OrderStatus.cancelled
        order.cancelled_by = CancelledBy.system
        order.cancellation_reason = "restaurant did not respond in time"

        db.add(OutboxEvent(**order_cancelled(order)))
        message = notify.for_status_change(
            order, restaurant.name, restaurant.prep_time_minutes
        )
        if message is not None:
            db.add(message)

        log.warning(
            "auto-cancelled %s: %s did not respond within %d minutes",
            order.code, restaurant.name, restaurant.acceptance_sla_minutes,
        )

    async def _flag_stuck(self, db, now: datetime) -> int:
        """Count orders stuck mid-cook. Counted and logged; NEVER acted on.

        The kitchen has committed to these. Only a human can decide what
        happened to food that is already being made, so the sweeper's entire
        contribution is to make the number visible instead of invisible.
        """
        rows = (
            (
                await db.execute(
                    select(Order, Restaurant)
                    .join(Restaurant, Restaurant.id == Order.restaurant_id)
                    .where(
                        Order.status == OrderStatus.preparing,
                        Order.is_demo.is_(False),
                    )
                )
            )
            .all()
        )
        stuck = 0
        for order, restaurant in rows:
            limit = timedelta(
                minutes=restaurant.prep_time_minutes * STUCK_PREP_MULTIPLE
            )
            if now - _aware(order.accepted_at or order.created_at) >= limit:
                stuck += 1
                log.warning(
                    "order %s has been preparing for %s — needs a human",
                    order.code, now - _aware(order.accepted_at or order.created_at),
                )
        self.stuck_count = stuck
        return stuck


def _aware(value: datetime) -> datetime:
    """SQLite reads `DateTime(timezone=True)` back naive; Postgres does not."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
