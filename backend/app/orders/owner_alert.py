"""Telling a restaurant owner that an order is sitting unaccepted.

⚠️ THE ONLY LAYER THAT REACHES A POCKETED PHONE. `components/console/NewOrderAlert.tsx`
makes a noise, but only while the console tab is open and the screen is on — a
phone with the screen off runs no JavaScript at all, so the chime, the banner
and the browser notification are all equally silent. Web Push would close part
of that and on iOS needs the console installed to a home screen first. A
WhatsApp message reaches a locked phone in a pocket on any handset.

⚠️ AND IT IS A BACKSTOP, NOT A RECEIPT. Only an order still unaccepted after
`owner_alert_after_seconds` is worth interrupting somebody for. A kitchen
watching the board accepts in seconds and is never messaged — alerting on every
order would cost a WhatsApp conversation each and train an owner to ignore the
one that matters, which is the same failure as an alarm nobody hears.

Same shape as `WalletWarner`, and it sends from NOKVO's own number for the same
reason: one template for every restaurant rather than one per WABA.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.channels import payloads
from app.channels.meta import MetaChannel
from app.core.config import settings
from app.core.db import as_utc
from app.core.observability import beat, loop_error as capture_loop_error, register_loop
from app.models.order import Order, OrderStatus
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.orders.owner_alert")

IDLE_SECONDS = 30.0
BATCH = 20

#: Every loop written after README §161 gets a ceiling: a tick that never
#: returns is indistinguishable from a dead process.
TICK_BUDGET_SECONDS = 60.0


def rupees(paise: int) -> str:
    return f"₹{paise / 100:,.0f}"


def configured() -> bool:
    return bool(
        settings.platform_phone_number_id
        and settings.platform_access_token
        and settings.new_order_template
    )


class OwnerAlerter:
    """Chases the owner about orders the kitchen has not looked at."""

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
        register_loop("owner-alerter", IDLE_SECONDS)
        self._task = asyncio.create_task(self._run(), name="owner-alerter")
        log.info("owner alerter started")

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
                log.error("owner alerter tick exceeded %ss", TICK_BUDGET_SECONDS)
                capture_loop_error("owner-alerter")
            except Exception:  # noqa: BLE001
                log.exception("owner alerter tick failed")
                capture_loop_error("owner-alerter")
            beat("owner-alerter")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._idle)
            except TimeoutError:
                pass

    async def drain_once(self) -> int:
        if not configured():
            return 0

        channel = self._channel or MetaChannel(
            settings.platform_access_token, settings.platform_phone_number_id
        )
        grace = max(0, settings.owner_alert_after_seconds)
        sent = 0

        async with self._sessions() as db:
            # ⚠️ `accepted_at IS NULL` AS WELL AS THE STATUS, the same belt the
            # SLA sweeper wears: an order a kitchen ever took responsibility for
            # must be unreachable from here, whatever its status says now.
            waiting = (
                await db.execute(
                    select(Order)
                    .where(
                        Order.status == OrderStatus.new,
                        Order.accepted_at.is_(None),
                        Order.owner_alerted_at.is_(None),
                    )
                    .order_by(Order.id)
                    .limit(BATCH)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()

            for order in waiting:
                placed = as_utc(order.created_at)
                if placed is None:
                    continue
                age = (datetime.now(UTC) - placed).total_seconds()
                # ⚠️ THE AGE FILTER IS IN PYTHON, NOT THE `WHERE`. `as_utc`
                # records why: SQLite hands back naive datetimes and compares
                # them as strings against an aware bind, so the same query
                # works in production and silently matches nothing in tests.
                if age < grace:
                    continue

                restaurant = await db.get(Restaurant, order.restaurant_id)
                if restaurant is None or not restaurant.owner_phone:
                    # Nothing to send to. Stamped so the loop does not re-read
                    # the same row forever looking for a number that is not
                    # coming — the console still shows the order.
                    order.owner_alerted_at = datetime.now(UTC)
                    continue

                try:
                    await channel.send(
                        payloads.static_button_template(
                            restaurant.owner_phone,
                            settings.new_order_template,
                            body=[
                                restaurant.name,
                                order.code,
                                rupees(order.total_paise),
                                str(int(age // 60)),
                            ],
                            language=settings.new_order_template_language or "en",
                        )
                    )
                except Exception as refused:  # noqa: BLE001
                    # ⚠️ LEFT NULL AND RETRIED. A template still in review and a
                    # Meta blip look identical here, and both fix themselves.
                    log.warning(
                        "could not alert the owner about order %s: %s",
                        order.code, refused,
                    )
                    continue

                order.owner_alerted_at = datetime.now(UTC)
                sent += 1
                self.sent_count += 1

            await db.commit()
        return sent
