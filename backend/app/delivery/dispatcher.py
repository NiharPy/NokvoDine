"""Booking couriers, out of band. The sixth background loop of this shape.

`OutboxRelay`, `Notifier`, `PreferenceProjector`, `OnboardingReconciler`,
`CatalogSyncer`, and now this — start/stop, `drain_once()` public so tests drive
it deterministically, `FOR UPDATE SKIP LOCKED`, an advisory lock, its own
session per tick, and a loop that outlives any error. At six the pattern is the
house style and deviating would be the surprising choice.

⚠️ WHY BOOKING IS NOT IN THE TRANSACTION THAT ACCEPTS THE ORDER.
`OrderService.set_status` is called synchronously from `PATCH /api/orders/{id}`
— the console's accept button. Booking a courier there would put Uber's latency
behind that button, and worse, a failure would land *after* the order is
`preparing` and the diner has been told the kitchen is cooking. So the accept
writes a `deliveries` row at `pending`, in the same transaction as the status
change and the outbox event, and this loop books it. Publishing is a consequence
of the write, never a precondition for it — `app/models/outbox.py:3-5`.

TWO JOBS, ONE TICK. Booking the pending, and re-checking the ones nobody has
heard from — because a missed webhook must not strand an order, which is the
reasoning `OnboardingReconciler` was built on.

⚠️ IT WRITES ORDERS' DELIVERIES, so it stops FIRST at shutdown, beside the SLA
sweeper (`app/main.py:138-140`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.delivery import registry
from app.delivery.base import Courier, CourierError, CourierFundsExhausted
from app.delivery.pricing import dropoff_from_order, pickup_from
from app.delivery.dispatch import Selection, select_courier
from app.delivery.status import apply_status
from app.models.delivery import (
    LIVE,
    CourierAccount,
    CourierProvider,
    CourierStat,
    Delivery,
    DeliveryStatus,
)
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.orders import notify
from app.wallet import service as wallet_service

log = logging.getLogger("nokvo.delivery.dispatcher")

#: A third advisory-lock namespace. `0x4E4B564F` is the outbox relay's and
#: `0x4E4B5301` is the SLA sweeper's; sharing one would make two unrelated loops
#: block each other for no reason anybody could later explain.
LOCK_NAMESPACE = 0x4E4B5302

IDLE_SECONDS = 10.0
BATCH = 10

#: Attempts before a delivery is abandoned to a human. Matches
#: `app/messaging/notifier.py:MAX_ATTEMPTS` — five is already generous for
#: something a person is waiting on, and looping harder buries the evidence.
MAX_ATTEMPTS = 5

#: How long a booked delivery may go unheard-from before it is re-checked.
#: Webhooks are the primary signal; this is the backstop.
STALE_AFTER = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes where Postgres hands back aware ones.

    Comparing the two raises `TypeError`, so everything read off a row is
    coerced — the same guard `app/catalog/syncer.py` applies and the one
    `CourierAccount.circuit_open` learned the hard way.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


class DeliveryDispatcher:
    """Books the pending, and chases the quiet."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.booked_count = 0
        self.failed_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("delivery_dispatcher", self._idle)
        self._task = asyncio.create_task(self._run(), name="delivery-dispatcher")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info(
            "delivery dispatcher stopped: %d booked, %d failed",
            self.booked_count, self.failed_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("delivery dispatcher tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("delivery_dispatcher", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("delivery_dispatcher")

            await asyncio.sleep(self._idle)

    async def _owns(self, db: AsyncSession) -> bool:
        """One replica per tick. Returns True off Postgres so tests run."""
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"),
            {"ns": LOCK_NAMESPACE},
        )
        return bool(got.scalar())

    async def drain_once(self) -> dict:
        """One pass. Public so a test can drive it without starting the loop."""
        booked = failed = checked = 0

        async with self._sessions() as db:
            if not await self._owns(db):
                return {"booked": 0, "failed": 0, "checked": 0}

            rows = (
                await db.execute(
                    select(Delivery)
                    .where(Delivery.status == DeliveryStatus.pending)
                    .order_by(Delivery.created_at)
                    .limit(self._batch)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()

            for delivery in rows:
                try:
                    if await self._book(db, delivery):
                        booked += 1
                    else:
                        failed += 1
                except Exception:  # noqa: BLE001 — one order must not stop the rest
                    log.exception("dispatch failed for delivery %s", delivery.id)
                    failed += 1

            checked = await self._reconcile(db)
            await db.commit()

        self.booked_count += booked
        self.failed_count += failed
        return {"booked": booked, "failed": failed, "checked": checked}

    # ---------------------------------------------------------- reconciling
    async def _reconcile(self, db: AsyncSession) -> int:
        """Ask about the ones nobody has heard from. Returns how many.

        ⚠️ A MISSED WEBHOOK MUST NOT STRAND AN ORDER. This is the same
        reasoning `OnboardingReconciler` was built on, and it applies harder
        here: a delivery whose callback was dropped sits at `booked` forever,
        the console shows a driver who never arrived, and nothing in the system
        ever notices. Webhooks are the fast path; this is the one that makes
        the fast path optional.

        Deliberately narrow — only live rows with an id to ask about, only
        those quiet for `STALE_AFTER`, and only a batch at a time. Polling
        every live delivery every ten seconds would spend a courier's rate
        limit on news the webhook was about to deliver anyway.
        """
        cutoff = _now() - STALE_AFTER
        rows = (
            await db.execute(
                select(Delivery)
                .where(
                    Delivery.status.in_(LIVE),
                    Delivery.external_id.is_not(None),
                    Delivery.updated_at < cutoff,
                )
                .order_by(Delivery.updated_at)
                .limit(self._batch)
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()

        checked = 0
        for delivery in rows:
            try:
                checked += await self._recheck(db, delivery)
            except Exception:  # noqa: BLE001 — one stale row must not stop the rest
                log.exception("could not re-check delivery %s", delivery.id)
        return checked

    async def _recheck(self, db: AsyncSession, delivery: Delivery) -> int:
        """One `track()` call, applied through the same path a webhook uses."""
        if delivery.provider is None:  # pragma: no cover — LIVE implies booked
            return 0

        pairs = await registry.couriers_for(db, delivery.restaurant_id)
        match = next(
            (
                (account, courier)
                for account, courier in pairs
                if courier.name == delivery.provider.value
            ),
            None,
        )
        if match is None:
            # Disabled since, or its circuit is open. Not an error: the row
            # keeps its status and the next tick asks again.
            return 0

        account, courier = match
        try:
            booking = await courier.track(delivery.external_id or "")
        except CourierError as exc:
            registry.record_failure(account)
            log.info("could not track %s: %s", delivery.external_id, exc)
            return 0
        finally:
            registry.persist_credentials(account, courier)

        registry.record_success(account)
        if booking is None:
            return 0

        await apply_status(
            db, delivery, DeliveryStatus(booking.status), booking=booking
        )
        # Touched either way, so a row the courier has nothing new to say about
        # is not re-asked every single tick.
        delivery.updated_at = _now()
        return 1

    # ------------------------------------------------------------- booking
    async def _book(self, db: AsyncSession, delivery: Delivery) -> bool:
        order = await db.get(Order, delivery.order_id)
        restaurant = await db.get(Restaurant, delivery.restaurant_id)
        if order is None or restaurant is None:  # pragma: no cover - FK holds
            delivery.status = DeliveryStatus.failed
            delivery.last_error = "order or restaurant missing"
            return False

        # ⚠️ AFFORDABILITY IS ASKED BEFORE THE ATTEMPT IS COUNTED, and that
        # ordering is the whole point. A wallet with no money in it is not a
        # courier refusing anything — no third party has been asked — so
        # spending the attempt budget on it would abandon the order to a human
        # after five ticks, for something a top-up fixes in one. The row stays
        # `pending` and every tick reconsiders it, which is what lets a top-up
        # release a held delivery on its own.
        #
        # Checked against `orders.delivery_paise` — what the diner was shown —
        # because no courier has been quoted yet at this point. It is the same
        # number `_queue_delivery` used when the kitchen accepted, and it is
        # checked again here because that was minutes ago and in another
        # transaction.
        #
        # ⚠️ A RESTAURANT WITH NO WALLET PASSES: not on the prepaid model, and
        # books exactly as it did before any of this existed.
        if not await wallet_service.can_dispatch(
            db, delivery.restaurant_id, order.delivery_paise or 0
        ):
            delivery.last_error = (
                "Delivery wallet cannot cover this delivery. Top it up, or "
                "switch to your own rider."
            )
            log.warning(
                "delivery %s held: wallet cannot cover %s paise",
                delivery.id, order.delivery_paise,
            )
            return False

        # ⚠️ SAME PLACEMENT, SAME REASON, A DIFFERENT WALLET. This is not
        # `delivery_wallets` — it is the balance on the restaurant's own Pidge
        # account, and NOKVO cannot read it, only be refused by it. A refusal
        # already seen recently (`CourierAccount.funds_on_hold`, README §73) is
        # not re-asked every ten seconds; it IS asked again once
        # `FUNDS_COOLING` elapses, or immediately after the console's "I've
        # topped up" probe clears the hold — so this still releases on its own.
        if await registry.all_funds_exhausted(db, delivery.restaurant_id):
            delivery.last_error = (
                "Your delivery partner's wallet is empty. Top it up on their "
                "dashboard, or switch to your own rider."
            )
            log.warning(
                "delivery %s held: every enabled courier is funds-exhausted",
                delivery.id,
            )
            return False

        delivery.attempts = (delivery.attempts or 0) + 1

        # Built by `pricing.py`, which checkout also uses. One definition, so a
        # booking cannot describe a different journey from the quote the diner
        # was shown for it.
        pickup = pickup_from(restaurant)
        dropoff = dropoff_from_order(order)

        # The quote is for when the food is READY, not for now. That is the
        # whole reason booking happens at acceptance rather than at hand-off:
        # the driver arrives as the food does.
        ready_at = _now() + timedelta(minutes=restaurant.prep_time_minutes or 0)

        selection = await select_courier(
            db,
            delivery.restaurant_id,
            pickup,
            dropoff,
            pickup_ready_at=ready_at,
            order_value_paise=order.total_paise,
        )
        if not selection.found:
            return await self._give_up(
                db, delivery, order, selection, "no courier would take it"
            )

        return await self._place(db, delivery, order, selection)

    async def _place(
        self,
        db: AsyncSession,
        delivery: Delivery,
        order: Order,
        selection: Selection,
    ) -> bool:
        assert selection.winner and selection.account and selection.courier
        courier: Courier = selection.courier
        account: CourierAccount = selection.account

        try:
            booking = await courier.book(
                selection.winner.quote,
                reference=order.code,
                # The real lines, not a placeholder. Uber refuses an empty
                # manifest outright, and this is what the courier shows the
                # person at the door.
                items=await _manifest_for(db, order),
            )
        except CourierFundsExhausted as exc:
            # ⚠️ NOT A FAILURE OF THE COURIER — `registry.record_failure` is
            # never called here, for the same reason §54 gives for not opening
            # a circuit over a permanent decline: nothing about the courier is
            # unreliable, its account is just out of money.
            #
            # ⚠️ THE ATTEMPT IS GIVEN BACK. `_book` already counted this one
            # before it knew the wallet was dry; undoing that is what keeps a
            # top-up from racing a five-attempt give-up clock it never should
            # have been running against.
            account.funds_exhausted_at = _now()
            delivery.attempts = max(0, (delivery.attempts or 0) - 1)
            delivery.last_error = str(exc)[:500]
            log.warning(
                "delivery %s held: %s's account is funds-exhausted",
                delivery.id, courier.name,
            )
            return False
        except CourierError as exc:
            registry.record_failure(account)
            registry.persist_credentials(account, courier)
            delivery.last_error = str(exc)[:500]
            log.warning("courier %s refused to book: %s", courier.name, exc)
            # NOT terminal while attempts remain: the next tick tries again, and
            # the circuit breaker means a courier that is genuinely down drops
            # out of the fan-out rather than being retried forever.
            if delivery.attempts >= MAX_ATTEMPTS:
                return await self._give_up(
                    db, delivery, order, selection, str(exc)
                )
            return False

        registry.record_success(account)
        # ⚠️ WITHOUT THIS THE THIRTY-DAY TOKEN IS FETCHED ON EVERY REQUEST.
        registry.persist_credentials(account, courier)
        # A successful booking is proof the wallet has money, whether or not
        # anything here had previously marked it dry.
        account.funds_exhausted_at = None
        account.funds_warned_at = None

        delivery.provider = CourierProvider(courier.name)
        delivery.status = DeliveryStatus.booked
        delivery.external_id = booking.external_id
        # ⚠️ WHAT THE DINER WAS SHOWN, not what we just re-quoted. The model
        # says so — "`quoted_fee_paise` is what the diner was shown at
        # checkout; `booked_fee_paise` is what the courier actually charged
        # when the order was accepted minutes later" — and recording the
        # booking-time quote in both would make the variance zero by
        # construction, which is the one thing these two columns exist to
        # measure.
        delivery.quoted_fee_paise = order.delivery_paise
        delivery.booked_fee_paise = booking.fee_paise
        delivery.tracking_url = booking.tracking_url
        delivery.courier_name = booking.courier_name
        delivery.courier_phone = booking.courier_phone
        delivery.pickup_eta = booking.pickup_eta
        delivery.dropoff_eta = booking.dropoff_eta
        delivery.decision = selection.decision
        delivery.booked_at = _now()

        # ⚠️ THE DEBIT, BESIDE THE FEE IT IS FOR AND IN THE SAME TRANSACTION.
        # `booked_fee_paise` is the only place the courier's real charge is
        # known, and a booking that failed never reaches this line.
        #
        # ⚠️ THIS MAY OVERDRAW, BY DESIGN AND BY AT MOST ONE DELIVERY. The
        # check above was against the QUOTE and §51 records that the booked
        # price can come back higher. The courier is booked; un-booking needs a
        # cancel call that can itself fail, and dropping the debit would lose a
        # charge that really happened. `DeliveryWallet.covers` then refuses the
        # next one, which is what bounds it.
        purse = await wallet_service.wallet_for(db, delivery.restaurant_id)
        if purse is not None and booking.fee_paise:
            await wallet_service.debit(
                db, purse, booking.fee_paise,
                delivery_id=delivery.id,
                note=f"{courier.name} · order {order.code}",
            )

        await _bump(
            db,
            delivery.restaurant_id,
            delivery.provider,
            booked=1,
            # None is not recorded: `courier_stats` averages what couriers
            # actually promised, and a substituted default is not a promise.
            pickup_eta_minutes=selection.winner.quote.pickup_eta_minutes,
        )
        log.info(
            "order %s dispatched to %s (%s)",
            order.code, courier.name, booking.external_id,
        )
        return True

    async def _give_up(
        self,
        db: AsyncSession,
        delivery: Delivery,
        order: Order,
        selection: Selection,
        reason: str,
    ) -> bool:
        """No courier, or too many attempts. THE ORDER IS NOT TOUCHED.

        `app/orders/sla.py:39-41` sets the precedent: orders mid-cook are
        "FLAGGED AND NEVER TOUCHED … only a human can decide what happened to
        real food". Cancelling here would destroy a meal that exists and make
        `notify.py` tell the diner "you haven't been charged" about it.

        The delivery is `failed`, the reason is on the row, and the console
        shows it. `RejectionReason.cannot_deliver` already exists for the human
        decision that follows.

        ⚠️ **AND THE DINER IS NOW TOLD, WHICH THEY WERE NOT.** Everything above
        was true and entirely invisible to them: the order stays `preparing`, so
        the tracker — which reads the ORDER — says "being cooked now" for as
        long as the problem lasts, and somebody who never opens it learns
        nothing at all. That is the test `app/orders/notify.py` applies to every
        push it kept: *"the product reaching out to say something the diner
        cannot otherwise learn"*. A cooked meal with no rider passes it.

        ⚠️ IT STILL DECIDES NOTHING. The message says what is true and promises
        a person, because this method has deliberately refused to decide
        anything — announcing a cancellation here would be the system making the
        call it just declined to make.
        """
        delivery.status = DeliveryStatus.failed
        delivery.last_error = reason[:500]
        delivery.decision = delivery.decision or selection.decision
        log.error(
            "order %s could not be dispatched after %d attempt(s): %s",
            delivery.order_id, delivery.attempts, reason,
        )
        await self._tell_the_diner(db, order)
        return False

    async def _tell_the_diner(self, db: AsyncSession, order: Order) -> None:
        """Queue the undeliverable notice, at most once per order.

        ⚠️ A SAVEPOINT, NOT A PRE-CHECK ALONE. `notifications.event_key` is
        UNIQUE and that constraint IS the deduplication — `deliveries` is one
        row per ATTEMPT, so a second dispatch for the same order reaches here a
        second time, and two replicas can reach it at once. A bare `add` would
        turn the expected duplicate into an `IntegrityError` that rolls back the
        whole tick, losing the `failed` write beside it. The idiom is
        `app/cart/idempotency.py`'s, for the same reason it gives.

        ⚠️ AND NOT FOR A DEMO ORDER. `app/orders/sla.py` excludes them from
        every sweep; a rehearsal must not put a real message on a real phone.
        """
        if order.is_demo:
            return

        # ⚠️ LOADED HERE RATHER THAN THREADED THROUGH. The two callers reach
        # this from different frames — one has the restaurant in scope and one
        # does not — and passing it would mean either a parameter that is
        # sometimes wrong or the same lookup written twice. `db.get` on a row
        # this session already holds is the identity map, not a query.
        restaurant = await db.get(Restaurant, order.restaurant_id)
        if restaurant is None:  # pragma: no cover — the FK holds
            return

        savepoint = await db.begin_nested()
        db.add(notify.undeliverable_warning(order, restaurant.name))
        try:
            await savepoint.commit()
        except IntegrityError:
            await savepoint.rollback()
            log.info(
                "order %s already has an undeliverable notice", order.code
            )


async def _manifest_for(db: AsyncSession, order: Order) -> list[str]:
    """What this order is, in words a courier can read out.

    Loaded explicitly rather than through `order.items`: the dispatcher's own
    session did not eager-load them, and a lazy load inside an async session
    raises `MissingGreenlet` from somewhere that names neither the order nor
    the query.
    """
    from app.models.order import OrderItem

    rows = (
        await db.execute(
            select(OrderItem).where(OrderItem.order_id == order.id)
        )
    ).scalars().all()
    return [
        f"{row.qty} × {row.name}" if row.qty > 1 else row.name for row in rows
    ]


async def _bump(
    db: AsyncSession,
    restaurant_id: int,
    provider: CourierProvider,
    *,
    booked: int = 0,
    delivered: int = 0,
    cancelled: int = 0,
    failed: int = 0,
    pickup_eta_minutes: float | None = None,
) -> None:
    """One counter row per (restaurant, provider), created on first use.

    Counters rather than a scan: `reliability.py` reads one row per provider to
    rank a fan-out, and aggregating `deliveries` at decision time would put a
    growing query on a path a diner is waiting on.
    """
    row = (
        await db.execute(
            select(CourierStat).where(
                CourierStat.restaurant_id == restaurant_id,
                CourierStat.provider == provider,
            )
        )
    ).scalar_one_or_none()

    if row is None:
        row = CourierStat(restaurant_id=restaurant_id, provider=provider)
        db.add(row)

    row.booked = (row.booked or 0) + booked
    row.delivered = (row.delivered or 0) + delivered
    row.cancelled = (row.cancelled or 0) + cancelled
    row.failed = (row.failed or 0) + failed
    if pickup_eta_minutes is not None:
        row.pickup_eta_minutes_total = (
            row.pickup_eta_minutes_total or 0.0
        ) + pickup_eta_minutes
        row.pickup_eta_samples = (row.pickup_eta_samples or 0) + 1
