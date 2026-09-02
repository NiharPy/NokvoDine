"""Telling a restaurant its delivery wallet is running out.

⚠️ BEFORE IT STOPS THEM, NOT AFTER. An empty wallet blocks dispatch, and a
kitchen discovering that with cooked food on the pass is the failure this
exists to prevent. `LOW_BALANCE_PAISE` is roughly two deliveries at the quotes
README §52 measured — enough notice to act on, not so much that it becomes
background noise.

TWO CHANNELS, AND ONLY ONE OF THEM NEEDS ANYTHING.

    the console banner   works today, gated on nothing
    a WhatsApp template  needs an approved template and a real sender

The banner is the reason this loop is an improvement rather than a
prerequisite: a restaurant that opens the orders board sees the warning whether
or not `WALLET_LOW_TEMPLATE` is set.

⚠️ SAME SENDER AND SAME CEILING AS THE RIDER'S LINK. NOKVO's own number for
every restaurant — one template instead of one per WABA — and still capped by
whatever `platform_phone_number_id` actually points at, which is a Meta test
number today. `app/self_delivery/notify.py` argues both at length.

The eighth loop of the established shape, and the only one that sends to a
restaurant OWNER rather than to a diner or a rider.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.channels import payloads
from app.channels.base import SendError
from app.channels.meta import MetaChannel
from app.core.config import settings
from app.core.money import rupees
from app.models.restaurant import Restaurant
from app.wallet import service

log = logging.getLogger("nokvo.wallet.warn")

#: An eighth advisory-lock namespace. `0x4E4B5303` is the rider notifier's.
LOCK_NAMESPACE = 0x4E4B5304

#: Slow on purpose. A wallet crossing the threshold is not urgent to the
#: minute, and a loop that wakes every few seconds to find nothing is pure
#: cost — the SLA sweeper's reasoning about how often "check for a condition"
#: needs to run.
IDLE_SECONDS = 120.0
BATCH = 20


class NoSender(RuntimeError):
    """No platform number, or no approved template. Never reaches a restaurant."""


def platform_channel() -> MetaChannel:
    if not (settings.platform_phone_number_id and settings.platform_access_token):
        raise NoSender("PLATFORM_PHONE_NUMBER_ID / PLATFORM_ACCESS_TOKEN unset")
    if not settings.wallet_low_template:
        raise NoSender("WALLET_LOW_TEMPLATE is unset")
    return MetaChannel(
        settings.platform_access_token, settings.platform_phone_number_id
    )


def message_for(restaurant: Restaurant, balance_paise: int) -> dict:
    """The template, with this restaurant's numbers in its body.

    ⚠️ POSITIONAL PARAMETERS, AND THE TEMPLATE OWNS THEIR ORDER. Meta matches
    `{{1}}`, `{{2}}` by position with no names involved, so a template edited in
    the dashboard to reorder its placeholders silently reassigns them. The one
    registered on the WABA reads: restaurant, balance.

    The button carries no suffix — this is a plain utility template pointing at
    the console, not a per-restaurant link — so `authentication_template`'s
    dynamic-URL machinery is deliberately not used.
    """
    return payloads.url_button_template(
        restaurant.owner_phone or "",
        settings.wallet_low_template,
        body=[restaurant.name, rupees(balance_paise)],
        # The console's own path. One segment, because Meta's dynamic URL
        # button appends exactly one runtime parameter to a registered base.
        url_suffix="orders",
        language=settings.wallet_low_template_language,
    )


class WalletWarner:
    """Tells a restaurant once, per dip, that its wallet is running out."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
        channel: MetaChannel | None = None,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._channel = channel
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.warned_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("wallet_warner", self._idle)
        self._task = asyncio.create_task(self._run(), name="wallet-warner")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("wallet warner stopped: %d warned", self.warned_count)

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("wallet warner tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("wallet_warner", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("wallet_warner")

            await asyncio.sleep(self._idle)

    async def _owns(self, db: AsyncSession) -> bool:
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
        warned = skipped = 0

        async with self._sessions() as db:
            if not await self._owns(db):
                return {"warned": 0, "skipped": 0}

            wallets = await service.low_and_unwarned(db, limit=self._batch)
            if not wallets:
                return {"warned": 0, "skipped": 0}

            try:
                channel = self._channel or platform_channel()
            except NoSender as exc:
                # ⚠️ NOT A FAILURE ON ANY WALLET, and nothing is stamped. The
                # console banner is already telling these restaurants; this
                # channel is simply not configured, which is one human fix
                # rather than a reason to mark twenty wallets as warned when
                # nobody was warned.
                log.info("not warning low wallets: %s", exc)
                return {"warned": 0, "skipped": len(wallets)}

            for wallet in wallets:
                restaurant = await db.get(Restaurant, wallet.restaurant_id)
                if restaurant is None or not restaurant.owner_phone:
                    # No number to reach them on. Stamped anyway: retrying every
                    # two minutes forever against a restaurant that has no owner
                    # phone is a log nobody will read.
                    service.mark_warned(wallet)
                    skipped += 1
                    continue

                try:
                    await channel.send(
                        message_for(restaurant, wallet.balance_paise)
                    )
                except SendError as exc:
                    # Left unstamped on purpose — the next tick tries again, and
                    # a permanent refusal is visible in the log rather than
                    # swallowed by a stamp that claims they were told.
                    log.warning(
                        "could not warn restaurant %s about its wallet: %s",
                        wallet.restaurant_id, exc,
                    )
                    continue

                service.mark_warned(wallet)
                warned += 1
                log.info(
                    "warned restaurant %s: wallet at %s paise",
                    wallet.restaurant_id, wallet.balance_paise,
                )

            await db.commit()

        self.warned_count += warned
        return {"warned": warned, "skipped": skipped}
