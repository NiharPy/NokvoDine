"""The loop that keeps every restaurant's catalog equal to its menu.

The fifth background loop of this shape — `OutboxRelay`, `Notifier`,
`PreferenceProjector`, `OnboardingReconciler`, and now this. Session factory
rather than session, bounded work per tick, `drain_once()` public so tests drive
it deterministically, and a loop that outlives any error.

IT IS NOT CALLED FROM THE CONSOLE. `app/api/menu.py` saves a dish and returns;
it does not wait on Meta and does not fail because a provider is down. Same
reasoning that made notifications outbox-driven rather than dual-written
(README §22): a console save is a local fact, and publishing it is a
consequence, never a precondition.

WHAT PACES IT. Meta allows **100 catalog batch calls per hour per catalog**, so
a restaurant is visited at most once every `MIN_INTERVAL` and only when its menu
has actually moved. `content_hash` in `sync.py` does the rest — an unchanged
menu produces no operations at all, so a quiet restaurant costs one cheap query
per pass and nothing else.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.catalog.provider import CatalogError, CatalogUnavailable
from app.catalog.registry import provider_for
from app.catalog.sync import CatalogSync
from app.models.catalog import CatalogProduct
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant
from app.models.whatsapp import ACTIVE, WhatsAppAccount

log = logging.getLogger("nokvo.catalog.syncer")

#: Advisory-lock namespace for the catalog syncer's tick.
#:
#: ⚠️ ADDED WHEN THE DEPLOYMENT GAINED A SECOND WORKER. Every other
#: background loop already guarded itself — the relay, the SLA sweeper,
#: the delivery dispatcher and the wallet warner with
#: `pg_try_advisory_xact_lock`, the notifier and rider notifier with
#: `SKIP LOCKED`. These two did not, which was harmless while exactly
#: one process existed and becomes pushing every menu change to Meta twice
#: the moment a second one does.
LOCK_NAMESPACE = 0x4e4b5305

# How often the loop wakes. Menu edits are not urgent — a dish appearing in the
# catalog a minute after it was saved is fine, and a tighter loop buys nothing
# against a per-hour rate limit.
IDLE_SECONDS = 60.0

# No restaurant is visited more often than this, however busy its console is.
MIN_INTERVAL = timedelta(minutes=2)

# Restaurants per tick. Bounded so one pass cannot spend minutes inside a
# provider API while every other tenant waits behind it.
BATCH = 5


class CatalogSyncer:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
        min_interval: timedelta = MIN_INTERVAL,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._min_interval = min_interval
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.synced_count = 0
        self.failed_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("catalog_syncer", self._idle)
        self._task = asyncio.create_task(self._run(), name="catalog-syncer")
        log.info("catalog syncer started (every %.0fs)", self._idle)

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
            "catalog syncer stopped (synced=%d failed=%d)",
            self.synced_count, self.failed_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("catalog syncer tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("catalog_syncer", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("catalog_syncer")

            await asyncio.sleep(self._idle)

    # ------------------------------------------------------------------ work
    async def _owns(self, db) -> bool:
        """Claim this tick for the current transaction, across replicas.

        ⚠️ `pg_try_advisory_xact_lock`, NOT the blocking form. A second worker
        that could not get the lock must move on and try again next tick — a
        loop that queued behind its twin would drift a whole interval every
        time and eventually run them back to back.

        Non-Postgres returns True: the offline suite runs on SQLite, which has
        no advisory locks and also no second worker.
        """
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"),
            {"ns": LOCK_NAMESPACE},
        )
        return bool(got.scalar())

    async def drain_once(self) -> int:
        """Sync the restaurants whose menus have moved. Returns how many ran."""
        async with self._sessions() as db:
            # ⚠️ FIRST, BEFORE ANY WORK. One worker per tick across the whole
            # deployment; the loser returns 0 and tries again next interval.
            if not await self._owns(db):
                return 0

            candidates = await self._candidates(db)
            if not candidates:
                return 0

            done = 0
            for restaurant, account in candidates:
                provider = provider_for(account)
                if provider is None:
                    continue
                try:
                    await CatalogSync(db, provider).run(restaurant, account.catalog_id)
                except CatalogUnavailable as exc:
                    # Structural, not transient — this deployment cannot manage
                    # this tenant's catalog at all. Said once per tick at INFO
                    # rather than screamed on every restaurant every minute.
                    log.info(
                        "catalog sync unavailable for %s: %s", restaurant.slug, exc
                    )
                    continue
                except CatalogError:
                    self.failed_count += 1
                    log.exception("catalog sync failed for %s", restaurant.slug)
                    continue
                except Exception:  # noqa: BLE001 — one tenant must not stop the rest
                    self.failed_count += 1
                    log.exception("catalog sync errored for %s", restaurant.slug)
                    continue
                self.synced_count += 1
                done += 1
            return done

    async def _candidates(self, db) -> list[tuple[Restaurant, WhatsAppAccount]]:
        """Restaurants worth visiting: connected, with a catalog, menu moved.

        "Menu moved" is `MAX(menu_items.updated_at) > MAX(catalog_products
        .synced_at)`, which is why `MenuItem.updated_at` was added. A restaurant
        whose menu has not changed since its last successful push is skipped
        without ever building a plan for it.

        Deliberately conservative: a restaurant with NO `catalog_products` rows
        yet always qualifies, so a first sync happens even though nothing has
        been "updated".
        """
        cutoff = datetime.now(UTC) - self._min_interval

        rows = (
            await db.execute(
                select(Restaurant, WhatsAppAccount)
                .join(
                    WhatsAppAccount,
                    WhatsAppAccount.restaurant_id == Restaurant.id,
                )
                .where(
                    WhatsAppAccount.status.in_(ACTIVE),
                    WhatsAppAccount.catalog_id.is_not(None),
                )
                .limit(self._batch * 4)
            )
        ).all()

        out: list[tuple[Restaurant, WhatsAppAccount]] = []
        for restaurant, account in rows:
            if len(out) >= self._batch:
                break

            last_synced = (
                await db.execute(
                    select(func.max(CatalogProduct.synced_at)).where(
                        CatalogProduct.restaurant_id == restaurant.id
                    )
                )
            ).scalar_one_or_none()

            if last_synced is None:
                out.append((restaurant, account))
                continue

            if last_synced.tzinfo is None:
                last_synced = last_synced.replace(tzinfo=UTC)
            if last_synced > cutoff:
                continue  # visited too recently

            last_edit = (
                await db.execute(
                    select(func.max(MenuItem.updated_at)).where(
                        MenuItem.restaurant_id == restaurant.id
                    )
                )
            ).scalar_one_or_none()
            if last_edit is None:
                continue
            if last_edit.tzinfo is None:
                last_edit = last_edit.replace(tzinfo=UTC)

            if last_edit > last_synced:
                out.append((restaurant, account))

        return out
