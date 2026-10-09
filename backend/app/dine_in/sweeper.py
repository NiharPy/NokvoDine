"""A table nobody closed, closed.

The failure this exists for, named in §190 before dine-in shipped and seen in
production the day it did:

> *"A diner seated at a sitting nobody closed can never order delivery again."*

`CartService.get_cart` resolves a seated diner to their table's shared cart, and
seating lives in a `table_sitting_members` row that only `sittings.close()`
clears. So a table left open does not merely clutter a console list — it
silently takes the ordinary ordering path away from every phone that scanned it,
for as long as it stays open. Staff closing the table is the intended exit;
staff forget, and the diner who pays for that has no way to tell what is wrong.

⚠️ **A SAFETY NET UNDER THE BUTTON, NOT A REPLACEMENT FOR IT.** The timeout is
hours, not minutes, so in normal service the staff button always wins. This only
fires on a table that genuinely went home without anyone noticing.

⚠️ **AND IT IS THE SAME `close()` THE CONSOLE CALLS**, deliberately: one closing
path, idempotent and `FOR UPDATE`-locked, which cancels an unpaid round and
restores its portions. A sweeper with its own private closing logic would be a
second definition of what closing means, and §190's whole argument for deriving
the once-per-sitting fee rather than stamping it was that a second writer is how
the two drift apart.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.core.observability import beat, capture_loop_error, register_loop
from app.models.cart import Cart
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.table import TableSitting, TableSittingMember

log = logging.getLogger("nokvo.dine_in.sweeper")

#: Every five minutes. Nothing here is urgent — the timeout is measured in
#: hours, so a tick that is a few minutes late changes nothing, and a cheap
#: query running twelve times an hour is not worth making cheaper.
IDLE_SECONDS = 300.0

#: Its own advisory-lock key, so this never contends with another loop's.
LOCK_NAMESPACE = 0x4E4B5653  # "NKVS"
LOCK_KEY = 0x53495454  # "SITT"

#: How many sittings one tick will close. A cap because each close cancels
#: rounds and restores portions, and a tick that found two hundred abandoned
#: tables is a bug report rather than a batch to grind through silently.
BATCH = 50


class SittingSweeper:
    """Closes table sittings that have had no activity for hours."""

    def __init__(
        self,
        session_factory: async_sessionmaker,
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._stopping = asyncio.Event()
        self._task: asyncio.Task | None = None
        self.closed_count = 0
        self.cancelled_count = 0
        #: Idle sittings this loop declined to close because they still owe for
        #: food (§205). The one thing it can no longer resolve by itself.
        self.owing_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its first
        # tick is a STALE heartbeat rather than an absent metric — an alert
        # cannot fire on a series that was never created.
        register_loop("sitting_sweeper", self._idle)
        self._task = asyncio.create_task(self._run(), name="sitting-sweeper")
        log.info(
            "sitting sweeper started (every %.0fs, idle after %dm)",
            self._idle, settings.dine_in_sitting_idle_minutes,
        )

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
            "sitting sweeper stopped (%d closed, %d unpaid rounds cancelled, "
            "%d left open owing)",
            self.closed_count, self.cancelled_count, self.owing_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("sitting sweep failed")
                capture_loop_error("sitting_sweeper", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE. The
                # heartbeat answers "is this loop running", not "is it
                # succeeding"; `nokvo_loop_errors_total` is what says it is
                # unhappy.
                beat("sitting_sweeper")
            await asyncio.sleep(self._idle)

    async def _owns(self, db) -> bool:
        """Claim this tick for the current transaction, across replicas.

        ⚠️ ONE LOCK FOR THE WHOLE TICK, NOT ONE PER RESTAURANT — a deliberate
        departure from `orders/sla.py`, which §190 pointed at. That sweeper locks
        per restaurant because it holds row locks on orders and one large tenant
        must not block the rest. This one reads a handful of open sittings across
        every tenant and closes the stale ones; the work is trivial and the
        contention it would be protecting against does not exist.

        `pg_try_advisory_xact_lock`, not the blocking form: a replica that cannot
        get the lock moves on and tries next tick. Non-Postgres returns True —
        the offline suite runs on SQLite, which has no advisory locks and also no
        second worker.
        """
        bind = db.get_bind() if hasattr(db, "get_bind") else getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) != "postgresql":
            return True
        got = (
            await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
                {"ns": LOCK_NAMESPACE, "key": LOCK_KEY},
            )
        ).scalar()
        return bool(got)

    # ------------------------------------------------------------------ work
    async def sweep_once(self) -> dict[str, int]:
        """One pass. Returns what it did, so tests can drive it deterministically."""
        from app.dine_in import sittings

        minutes = settings.dine_in_sitting_idle_minutes
        now = datetime.now(UTC)
        cutoff = now - timedelta(minutes=minutes)
        closed = cancelled = owing = 0

        async with self._sessions() as db:
            if not await self._owns(db):
                return {"closed": 0, "cancelled": 0, "owing": 0}

            open_sittings = list(
                (
                    await db.execute(
                        select(TableSitting)
                        .where(TableSitting.closed_at.is_(None))
                        .order_by(TableSitting.opened_at)
                        .limit(self._batch)
                    )
                )
                .scalars()
                .all()
            )

            for sitting in open_sittings:
                last = await self._last_activity(db, sitting)
                if last > cutoff:
                    continue

                restaurant = await db.get(Restaurant, sitting.restaurant_id)
                if restaurant is None:
                    # The tenant is gone and the cascade will take the sitting;
                    # `close()` needs a restaurant to notify, so skip rather
                    # than invent one.
                    continue

                # ⚠️ THE CONSOLE'S OWN CLOSE, not a private copy. Idempotent and
                # locked, so a staff tap landing in the same second is safe.
                #
                # ⚠️ **AND SINCE §205 IT CAN REFUSE, WHICH IS THE WHOLE REASON
                # THIS SWEEPER DID NOT HAVE TO BE DELETED.** A running tab makes
                # an unpaid round food that was cooked and eaten, so closing a
                # table that still owes would cancel a served dinner and restore
                # portions somebody finished an hour ago — on the three-hour
                # timer, which a long meal reaches by design.
                #
                # Skipped rather than forced: `dine_in_sitting_idle_minutes`
                # exists so a diner is not stuck seated forever, and that is a
                # convenience. Writing off a real bill to deliver it is not a
                # trade this loop may make on its own.
                try:
                    cancelled += await sittings.close(db, sitting, restaurant)
                except sittings.Unsettled as owed:
                    owing += 1
                    log.info(
                        "sitting %s on table %s is idle since %s and NOT closed "
                        "— %s. Staff settle it or record a walk-out.",
                        sitting.id, sitting.table_id,
                        last.isoformat(timespec="minutes"), owed,
                    )
                    continue
                closed += 1
                log.info(
                    "sitting %s on table %s closed by sweeper — idle since %s",
                    sitting.id, sitting.table_id, last.isoformat(timespec="minutes"),
                )

        self.closed_count += closed
        self.cancelled_count += cancelled
        # ⚠️ REPORTED, NOT JUST SKIPPED. A table left open because it owes is
        # the one thing this loop can no longer fix by itself, so it has to be
        # countable — `Diagnose / dine-in` reads the open sittings and this is
        # the number that says which of them are waiting on money rather than
        # on a group that has not left yet.
        self.owing_count += owing
        return {"closed": closed, "cancelled": cancelled, "owing": owing}

    async def _last_activity(self, db, sitting: TableSitting) -> datetime:
        """The most recent thing that happened at this table.

        ⚠️ **FOUR SOURCES, AND LEAVING ANY OUT CLOSES A LIVE TABLE.** `opened_at`
        alone would close a long meal that is still ordering. The cart alone
        would close a table that has paid every round and is waiting for dessert
        to arrive. A diner who joins late is activity, and so is a round placed
        an hour after the last cart edit.

        The maximum of:

          - `opened_at` — the floor, so a brand-new empty sitting is never stale
          - the latest member's `joined_at`
          - the shared cart's `updated_at`, which moves on every line added
          - the latest order's `created_at`, which covers a paid round
        """
        times = [_aware(sitting.opened_at)]

        joined = (
            await db.execute(
                select(func.max(TableSittingMember.joined_at)).where(
                    TableSittingMember.sitting_id == sitting.id
                )
            )
        ).scalar()
        if joined is not None:
            times.append(_aware(joined))

        touched = (
            await db.execute(
                select(func.max(Cart.updated_at)).where(
                    Cart.table_sitting_id == sitting.id
                )
            )
        ).scalar()
        if touched is not None:
            times.append(_aware(touched))

        ordered = (
            await db.execute(
                select(func.max(Order.created_at)).where(
                    Order.table_sitting_id == sitting.id
                )
            )
        ).scalar()
        if ordered is not None:
            times.append(_aware(ordered))

        return max(times)


def _aware(value: datetime) -> datetime:
    """SQLite hands back naive datetimes; Postgres does not.

    The same helper `orders/sla.py` ends with, for the same reason: comparing a
    naive timestamp to an aware `now` raises, and it raises in the sweeper rather
    than in a test.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
