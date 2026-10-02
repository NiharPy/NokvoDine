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

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.menu import inventory
from app.models.order import CancelledBy, Order, OrderStatus
from app.models.restaurant import Restaurant
from app.orders import notify

log = logging.getLogger("nokvo.orders.sla")

#: What the sweeper writes into `orders.cancellation_reason`.
#:
#: ⚠️ **CONSTANTS BECAUSE THE COLUMN IS FREE TEXT AND THESE ARE THE PROOF OF
#: IT.** `orders.cancellation_reason` is a `String(200)`, not a
#: `RejectionReason` — these two sentences and `OrderService.cancel`'s argument
#: are why. Typing it as the enum in `OrderOut` made one swept order 500 the
#: console's whole order list, and the test that now pins that imports these
#: rather than retyping them, so a reworded sweeper cannot quietly un-cover it.
#:
#: `SWEPT_UNPAID` is also READ, in `app/orders/notify.py`, to choose the
#: diner's wording — it was a second copy of the same literal.
SWEPT_UNACCEPTED = "restaurant did not respond in time"
SWEPT_UNPAID = "payment was not completed"

# Namespaced like the relay's, and a DIFFERENT namespace so the two locks cannot
# collide on the same restaurant id.
#: How long a diner has to finish paying before the order is let go.
#:
#: ⚠️ GENEROUS RATHER THAN TIGHT. The diner leaves WhatsApp for a UPI app and
#: may be interrupted; cancelling underneath somebody mid-payment would refuse
#: money already in flight. An abandoned row costing an hour is the cheaper
#: mistake of the two.
PAYMENT_WINDOW_MINUTES = 60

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
        result = {"warned": 0, "cancelled": 0, "stuck": 0, "expired": 0}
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
                        .order_by(func.coalesce(Order.paid_at, Order.created_at))
                        .limit(self._batch)
                        .with_for_update(skip_locked=True, of=Order)
                    )
                )
                .all()
            )

            # ⚠️ COLLECTED, NOT REFUNDED IN THE LOOP. This transaction holds
            # `FOR UPDATE` row locks and an advisory lock per restaurant, and a
            # Cashfree call inside it would hold both for the length of an HTTP
            # round trip — across a whole batch, on a loop that runs every
            # minute. `_auto_cancel` is synchronous for the same reason.
            refundable: list[Order] = []
            owned: dict[int, bool] = {}
            for order, restaurant in rows:
                if restaurant.id not in owned:
                    owned[restaurant.id] = await self._owns(db, restaurant.id)
                if not owned[restaurant.id]:
                    continue

                sla = timedelta(minutes=restaurant.acceptance_sla_minutes)
                age = now - _aware(order.paid_at or order.created_at)

                if age >= sla:
                    self._auto_cancel(db, order, restaurant)
                    # ⚠️ **THE PORTIONS GO BACK HERE, AND NOWHERE ELSE WOULD
                    # DO IT.** `_auto_cancel` bypasses
                    # `OrderService.set_status` on purpose, so the restore
                    # wired into that method never fires for an order nobody
                    # answered — and GUARD 1 above means every order in this
                    # batch has `accepted_at IS NULL`, which is exactly the
                    # "the kitchen never made it" case where the food still
                    # exists. A kitchen that misses five orders overnight would
                    # otherwise open to dishes switched off for meals it never
                    # cooked.
                    #
                    # In the loop rather than after the commit, unlike the
                    # refund: this is a database write that belongs in the same
                    # transaction as the cancellation, not a network call. The
                    # rule the refund obeys is "no HTTP under a row lock", and
                    # a query is not HTTP — `self._owns` above is one too.
                    await inventory.restore_for_order(db, order.id)
                    # Refunded after the commit below, never here — see
                    # `_refund_cancelled`.
                    refundable.append(order)
                    result["cancelled"] += 1
                    self.cancelled_count += 1
                elif age >= sla / 2 and order.sla_warned_at is None:
                    # GUARD 3. Exactly once, because `sla_warned_at` is set here
                    # and this branch requires it to be NULL.
                    db.add(notify.slow_order_warning(order, restaurant.name))
                    order.sla_warned_at = now
                    result["warned"] += 1
                    self.warned_count += 1

            result["expired"] = await self._expire_unpaid(db, now)
            result["stuck"] = await self._flag_stuck(db, now)
            await db.commit()

            # ⚠️ **THE THIRD CANCELLATION PATH, AND THE ONE THAT WOULD HAVE
            # BEEN MISSED.** A restaurant rejecting and a diner cancelling both
            # run through `OrderService.set_status`, which settles money itself.
            # This sweeper deliberately bypasses `set_status` — so a refund
            # wired only there would silently never fire for an order nobody
            # answered, which is precisely the case where the diner is most
            # owed their money and least likely to be told.
            await self._refund_cancelled(db, refundable)
            # Also recover late-payment refunds and prior gateway failures.
            # The obligation remains on the order until a refund is accepted.
            retry = (await db.execute(
                select(Order).where(
                    Order.status == OrderStatus.cancelled,
                    Order.paid_at.is_not(None),
                    Order.payment_txnid.is_not(None),
                    Order.refunded_at.is_(None),
                    Order.is_demo.is_(False),
                ).order_by(Order.paid_at, Order.id).limit(self._batch)
            )).scalars().all()
            await self._refund_cancelled(db, [o for o in retry if o not in refundable])

        if any(result.values()):
            log.info(
                "SLA sweep: warned=%d auto-cancelled=%d stuck=%d expired=%d",
                result["warned"], result["cancelled"], result["stuck"], result["expired"],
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
        order.cancellation_reason = SWEPT_UNACCEPTED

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

    async def _expire_unpaid(self, db, now: datetime) -> int:
        """Expire abandoned checkouts, with one cancellation event and message.

        A conditional write arbitrates with payment capture even on SQLite,
        where SKIP LOCKED is omitted. A late success is recorded and refunded
        by payments.apply_payment, never resurrected into a kitchen order.
        The closed cart stays historical: a reorder must recheck today's menu.
        """
        window = timedelta(minutes=PAYMENT_WINDOW_MINUTES)
        rows = (
            await db.execute(
                select(Order, Restaurant)
                .join(Restaurant, Restaurant.id == Order.restaurant_id)
                .where(
                    Order.status == OrderStatus.pending_payment,
                    Order.paid_at.is_(None),
                    Order.created_at <= now - window,
                    Order.is_demo.is_(False),
                )
                .order_by(Order.created_at, Order.id)
                .limit(self._batch)
                .with_for_update(skip_locked=True, of=Order)
            )
        ).all()

        from app.models.outbox import OutboxEvent
        from app.orders.events import order_cancelled

        expired = 0
        for order, restaurant in rows:
            claimed = await db.execute(
                update(Order).where(
                    Order.id == order.id,
                    Order.status == OrderStatus.pending_payment,
                    Order.paid_at.is_(None),
                ).values(
                    status=OrderStatus.cancelled,
                    cancelled_by=CancelledBy.system,
                    cancellation_reason=SWEPT_UNPAID,
                ).execution_options(synchronize_session=False)
            )
            if not claimed.rowcount:
                continue
            await db.refresh(order)
            db.add(OutboxEvent(**order_cancelled(order)))
            message = notify.for_status_change(
                order, restaurant.name, restaurant.prep_time_minutes
            )
            if message is not None:
                db.add(message)
            # Same reasoning as the auto-cancel above, and an even clearer
            # case: a `pending_payment` order was never visible to the kitchen
            # at all, so nothing was ever cooked. Its portions have been held
            # since placement by somebody who walked away from a checkout.
            await inventory.restore_for_order(db, order.id)
            expired += 1
            log.info("expired unpaid order %s", order.code)
        return expired

    async def _refund_cancelled(self, db, orders: list[Order]) -> None:
        """Give back the money for orders nobody answered.

        One at a time and never raising: a gateway refusing one refund must not
        stop the next, and must not fail the sweep — the cancellations are
        already committed and the diners already told. `payments.refund_for`
        records its own failure on the row, and the deterministic `refund_id`
        means the next tick asks for the same refund rather than a second one.
        """
        if not orders:
            return
        from app.orders import payments

        for order in orders:
            try:
                await payments.refund_for(
                    db, order, reason=order.cancellation_reason or "order cancelled"
                )
            except Exception:  # noqa: BLE001 — one bad refund must not stop the rest
                log.exception("could not refund auto-cancelled order %s", order.code)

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
