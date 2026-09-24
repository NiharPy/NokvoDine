"""Sending a new rider the Android app.

⚠️ WHY THIS IS A LOOP AND NOT A LINE IN THE CREATE ENDPOINT. A rider is added
from the console, and a WhatsApp send inside that request has two failure modes
and both are bad: swallow the error and the invite is lost silently, or raise it
and adding a rider fails because Meta was briefly slow. A column and a loop make
the send retryable, make "who has not been invited" a query, and make resend a
single UPDATE.

⚠️ AND IT IS NOKVO'S OWN NUMBER, NEVER THE RESTAURANT'S — the same rule
`notify.py` states for the handover. The rider has never messaged the
restaurant, and the restaurant's WABA quality rating should not carry a message
NOKVO chose to send.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.channels import payloads
from app.channels.meta import MetaChannel
from app.core.config import settings
from app.core.observability import beat, loop_error as capture_loop_error, register_loop
from app.models.restaurant import Restaurant
from app.models.self_delivery import DeliveryPartner

log = logging.getLogger("nokvo.self_delivery.invite")

IDLE_SECONDS = 30.0
BATCH = 20

#: Bounded for the reason `app/marketing/sender.py` records at length: a tick
#: that never returns is indistinguishable from a dead process, and cost ten
#: hours of unsent campaigns on 2026-09-23. Every loop written after that one
#: gets a ceiling.
TICK_BUDGET_SECONDS = 60.0


def configured() -> bool:
    return bool(
        settings.platform_phone_number_id
        and settings.platform_access_token
        and settings.rider_app_template
    )


class RiderInviter:
    """Hands every new rider the app, once."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        idle_seconds: float = IDLE_SECONDS,
        channel: MetaChannel | None = None,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._channel = channel
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.sent_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        register_loop("rider-inviter", IDLE_SECONDS)
        self._task = asyncio.create_task(self._run(), name="rider-inviter")
        log.info("rider inviter started")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                async with asyncio.timeout(TICK_BUDGET_SECONDS):
                    await self.drain_once()
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                log.error("rider inviter tick exceeded %ss", TICK_BUDGET_SECONDS)
                capture_loop_error("rider-inviter")
            except Exception:  # noqa: BLE001 — outlive any error
                log.exception("rider inviter tick failed")
                capture_loop_error("rider-inviter")
            beat("rider-inviter")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._idle)
            except TimeoutError:
                pass

    async def drain_once(self) -> int:
        """Invite everyone who is owed one. Returns how many were sent."""
        if not configured():
            return 0

        channel = self._channel or MetaChannel(
            settings.platform_access_token, settings.platform_phone_number_id
        )

        sent = 0
        async with self._sessions() as db:
            # ⚠️ `skip_locked` FOR THE REASON THE DOCKERFILE GIVES: the api runs
            # two workers, and without it both read the same rider and both
            # send — a rider gets the invite twice and NOKVO pays for both.
            waiting = (
                await db.execute(
                    select(DeliveryPartner)
                    .where(
                        DeliveryPartner.app_invited_at.is_(None),
                        DeliveryPartner.active.is_(True),
                    )
                    .order_by(DeliveryPartner.id)
                    .limit(BATCH)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()

            for rider in waiting:
                restaurant = await db.get(Restaurant, rider.restaurant_id)
                try:
                    await channel.send(
                        payloads.static_button_template(
                            rider.phone,
                            settings.rider_app_template,
                            body=[
                                rider.name.split()[0] if rider.name else "there",
                                restaurant.name if restaurant else "your restaurant",
                            ],
                            # ⚠️ `or "en"` BECAUSE A BLANK IS NOT THE
                            # DEFAULT. The templates ship
                            # `RIDER_APP_TEMPLATE_LANGUAGE=` and pydantic reads
                            # that as "" — which overrides the field default
                            # rather than falling back to it, and Meta refuses
                            # a template send with an empty language code.
                            language=settings.rider_app_template_language or "en",
                        )
                    )
                except Exception as refused:  # noqa: BLE001
                    # ⚠️ LEFT NULL AND RETRIED, NOT PARKED. The realistic
                    # failures are a template still in review and a number
                    # typed wrong; the first fixes itself and the second is
                    # visible in `diagnose riders`. Stamping the column on a
                    # failure would silently deny a working rider the app.
                    log.warning(
                        "could not invite rider %s: %s", rider.id, refused
                    )
                    continue

                rider.app_invited_at = datetime.now(UTC)
                sent += 1
                self.sent_count += 1

            await db.commit()
        return sent
