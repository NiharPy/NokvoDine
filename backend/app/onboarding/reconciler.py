"""Polling onboarding to completion.

THE REASON THIS EXISTS: Gupshup documents no webhook that fires when embedded
signup finishes. Their own support notes say so explicitly for the OBO-to-
Embedded conversion, and nothing in the partner docs contradicts it for the
main flow. So there is no event to react to — an account reaches `live` because
something asked, or it never reaches it at all.

Same shape as `OutboxRelay`, `Notifier` and `PreferenceProjector`, and started
beside them: a factory rather than a session (each tick owns its transaction),
a bounded batch, backoff when idle, `drain_once()` public so tests drive it
deterministically, and a loop that outlives any error. The fourth loop of this
kind in the codebase — at this point the pattern is the house style, and
deviating from it would be the surprising choice.

ONE DIFFERENCE FROM THE OTHER THREE, and it is deliberate. Those drain a queue
and stop when it is empty; this one polls an external system on a fixed
interval, so a "successful" tick that changed nothing is the normal case rather
than a signal to speed up. It backs off on emptiness, not on failure.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.models.whatsapp import POLLED, WhatsAppAccount
from app.onboarding.provider import OnboardingProvider
from app.onboarding.service import OnboardingService

log = logging.getLogger("nokvo.onboarding.reconciler")

ACTOR = "reconciler"

# Bounded so one tick cannot spend minutes inside the provider API while a
# console request waits on the same partner token.
BATCH = 20

# A restaurant can sit in `awaiting_meta` for days — business verification is
# not fast. Polling every account every tick would be pointless load on the
# partner API, so each account is revisited on its own interval.
MIN_INTERVAL = timedelta(seconds=20)


class OnboardingReconciler:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        provider: OnboardingProvider | None = None,
        *,
        batch_size: int = BATCH,
        idle_seconds: float | None = None,
    ) -> None:
        self._sessions = session_factory
        self._provider = provider
        self._batch = batch_size
        self._idle = (
            idle_seconds
            if idle_seconds is not None
            else settings.onboarding_poll_seconds
        )
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.polled_count = 0
        self.promoted_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        self._task = asyncio.create_task(self._run(), name="onboarding-reconciler")
        log.info("onboarding reconciler started (every %.0fs)", self._idle)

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
            "onboarding reconciler stopped (polled=%d promoted=%d)",
            self.polled_count, self.promoted_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the loop must outlive any error
                log.exception("onboarding reconciler tick failed")
            await asyncio.sleep(self._idle)

    # ------------------------------------------------------------------ work
    async def drain_once(self) -> int:
        """Poll one batch of mid-onboarding accounts. Returns how many were polled."""
        cutoff = datetime.now(UTC) - MIN_INTERVAL

        async with self._sessions() as db:
            rows = (
                (
                    await db.execute(
                        select(WhatsAppAccount)
                        .where(
                            WhatsAppAccount.status.in_(POLLED),
                            or_(
                                WhatsAppAccount.polled_at.is_(None),
                                WhatsAppAccount.polled_at < cutoff,
                            ),
                        )
                        .order_by(WhatsAppAccount.polled_at.asc().nullsfirst())
                        .limit(self._batch)
                    )
                )
                .scalars()
                .all()
            )
            if not rows:
                return 0

            service = OnboardingService(db, self._provider)
            polled = 0
            for account in rows:
                was_live = account.went_live_at is not None
                try:
                    await service.poll(account, actor=ACTOR)
                except Exception:  # noqa: BLE001
                    # One tenant's provider error must not stop the others in
                    # this batch from being polled.
                    log.exception(
                        "polling restaurant %s failed", account.restaurant_id
                    )
                    continue
                polled += 1
                self.polled_count += 1
                if not was_live and account.went_live_at is not None:
                    self.promoted_count += 1

            return polled
