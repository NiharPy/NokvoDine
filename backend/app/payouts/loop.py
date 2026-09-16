"""The automated half: computing what to pay, on a timer.

⚠️ **THIS LOOP NEVER SENDS MONEY.** It builds `queued` batches and stops. The
decision recorded with this feature was that everything is automated except the
moment money leaves, and that boundary lives here: a bug in the share
calculation costs a wrong number on a screen, not a transfer to every restaurant
on the platform.

⚠️ **AND IT ALSO CONFIRMS**, which is not the same thing. A batch a person
released is in flight, and somebody has to ask the gateway how it ended —
without that, nothing ever reaches `paid` and no order is ever stamped
`split_at`, so the debt stays on the books forever and the next build refuses to
re-queue it. Confirming is a read; it moves nothing.

Same shape as `BillingReconciler` and the five loops beside it — declared
heartbeat, bounded batch, backoff when idle, and a tick that outlives its own
errors.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.observability import beat, capture_loop_error, register_loop
from app.models.payout import Payout, PayoutStatus
from app.payouts import service

log = logging.getLogger("nokvo.payouts.loop")

#: Quarter-hourly. A payable is not urgent — what matters is that it is never
#: forgotten — and every tick is one aggregate query when there is nothing owed.
IDLE_SECONDS = 900.0

#: How many in-flight batches to ask about per tick. Bounded for the reason
#: every loop here is: one slow gateway must not hold the tick open.
BATCH = 20

#: ⚠️ THE SAME NAMESPACE DISCIPLINE THE OTHER LOOPS USE. Two replicas building
#: batches at once would both read the same owed orders; the unique index on
#: `payout_items` would refuse the second, but as an IntegrityError mid-tick
#: rather than as a clean skip.
LOCK_NAMESPACE = 8391


class PayoutBuilder:
    """Queues what is owed, and closes what has already been sent."""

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
        self.queued_count = 0
        self.confirmed_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        register_loop("payout_builder", self._idle)
        self._task = asyncio.create_task(self._run(), name="payout-builder")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info(
            "payout builder stopped: %d queued, %d confirmed",
            self.queued_count, self.confirmed_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("payout builder tick failed")
                capture_loop_error("payout_builder", exc)
            finally:
                beat("payout_builder")
            await asyncio.sleep(self._idle)

    async def drain_once(self) -> dict:
        result = {"queued": 0, "confirmed": 0}
        async with self._sessions() as db:
            if not await self._owns(db):
                return result

            built = await service.build_batches(
                db, minimum_paise=settings.payout_minimum_paise
            )
            result["queued"] = len(built)
            self.queued_count += len(built)
            if built:
                log.info(
                    "queued %d payout batch(es) totalling %d paise",
                    len(built), sum(int(p.amount_paise) for p in built),
                )

            result["confirmed"] = await self._confirm_released(db)
        return result

    async def _confirm_released(self, db: AsyncSession) -> int:
        """Ask about batches somebody released. A read, never a send."""
        rows = (
            await db.execute(
                select(Payout)
                .where(Payout.status == PayoutStatus.released)
                .options(selectinload(Payout.items))
                .order_by(Payout.id)
                .limit(self._batch)
            )
        ).scalars().all()

        closed = 0
        for payout in rows:
            try:
                after = await service.confirm(db, payout)
            except Exception:  # noqa: BLE001 — one stale batch must not stop the rest
                log.exception("could not confirm payout %s", payout.id)
                continue
            if after is not PayoutStatus.released:
                closed += 1
                self.confirmed_count += 1
        return closed

    async def _owns(self, db: AsyncSession) -> bool:
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"),
            {"ns": LOCK_NAMESPACE},
        )
        return bool(got.scalar())
