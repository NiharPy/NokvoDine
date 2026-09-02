"""Telling the rider, from NOKVO's own number.

WHY A BACKGROUND LOOP AND NOT AN INLINE SEND. The run is written inside
`OrderService.set_status`'s transaction, beside the status change, the outbox
event and the diner's notification. A Graph call in there would put a third
party's latency behind the console's "Food ready" button and could fail AFTER
the order has already moved — the same argument `_queue_delivery` makes for the
courier dispatcher, and the seventh loop of this established shape.

⚠️ ONE SENDER FOR EVERY RESTAURANT: NOKVO'S OWN NUMBER, AND THIS IS THE
OPPOSITE OF WHAT SIGN-IN DOES. `app/identity/sender.py` falls back to the
restaurant's own number because an owner whose WhatsApp connection is broken
cannot receive a code sent through it — a circularity that does not exist here.
Without it, the argument that chain gave up on holds in full: one sender is ONE
template, rather than a template needing approval on every WABA the platform
ever onboards, and a rider working two restaurants sees one consistent sender.

⚠️ AN UNSET TEMPLATE REFUSES TO SEND. It does not fall back to free-form text.
A rider has never messaged NOKVO, so Meta's 24-hour customer service window is
shut before the first message is ever sent — text would deliver for nobody
while looking, from this side, exactly like it worked.

⚠️ THE TOKEN IS MINTED HERE, NOT AT OFFER TIME. Only its HMAC is stored, so the
plaintext cannot be recovered later; it exists for the length of one send and
is never logged. A failed send discards it and the next attempt mints a fresh
one, which is better than reusing a token that has already been through a
request that went wrong.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.channels import payloads
from app.channels.base import SendError
from app.channels.meta import MetaChannel
from app.core.config import settings
from app.core.money import rupees
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.self_delivery import DeliveryRun, RunStatus
from app.self_delivery import runs

log = logging.getLogger("nokvo.self_delivery.notify")

#: A seventh advisory-lock namespace. `0x4E4B564F` is the outbox relay's,
#: `0x4E4B5301` the SLA sweeper's and `0x4E4B5302` the courier dispatcher's;
#: sharing one would make two unrelated loops block each other for a reason
#: nobody could later reconstruct.
LOCK_NAMESPACE = 0x4E4B5303

IDLE_SECONDS = 5.0
BATCH = 10

#: Matches `app/messaging/notifier.py` and the courier dispatcher. Five is
#: already generous for something a person is waiting on, and looping harder
#: buries the evidence under retries.
MAX_ATTEMPTS = 5


def _now() -> datetime:
    return datetime.now(UTC)


class NoPlatformSender(RuntimeError):
    """NOKVO has no number configured, or no approved template to send with."""


def platform_channel() -> MetaChannel:
    """NOKVO's own number. Never a restaurant's — see the module docstring."""
    if not (settings.platform_phone_number_id and settings.platform_access_token):
        raise NoPlatformSender(
            "PLATFORM_PHONE_NUMBER_ID / PLATFORM_ACCESS_TOKEN are unset"
        )
    if not settings.self_delivery_template:
        raise NoPlatformSender("SELF_DELIVERY_TEMPLATE is unset")
    return MetaChannel(
        settings.platform_access_token, settings.platform_phone_number_id
    )


def message_for(
    run: DeliveryRun, order: Order, restaurant: Restaurant, token: str
) -> dict:
    """The template, with this order's details in its body.

    ⚠️ THE BODY PARAMETERS ARE POSITIONAL AND THE TEMPLATE OWNS THEIR ORDER —
    Meta matches `{{1}}`, `{{2}}` … by position, with no names involved. The
    template registered on the WABA reads, in this order:
    restaurant, order code, total, address.

    The button carries the TOKEN ALONE, not a URL. Meta's dynamic URL button
    holds the base — `<PUBLIC_BASE_URL>/r/` — and appends one parameter;
    sending a whole URL produces a link with the base in it twice, which is not
    an error at the API and is a dead link on a phone.
    """
    return payloads.url_button_template(
        # ⚠️ THE SNAPSHOT ON THE RUN, NOT THE PARTNER ROW. Correcting a typo in
        # a rider's number tomorrow must not redirect a message that describes
        # what was decided today — the reasoning `orders.delivery_address_text`
        # carries, applied to a recipient.
        run.partner_phone or "",
        settings.self_delivery_template,
        body=[
            restaurant.name,
            order.code,
            rupees(order.total_paise),
            order.delivery_address_text or "address with the kitchen",
        ],
        url_suffix=token,
        language=settings.self_delivery_template_language,
    )


class RiderNotifier:
    """Hands every freshly offered run its link. The seventh loop of the shape."""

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
        self.sent_count = 0
        self.failed_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("rider_notifier", self._idle)
        self._task = asyncio.create_task(self._run(), name="rider-notifier")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info(
            "rider notifier stopped: %d sent, %d failed",
            self.sent_count, self.failed_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("rider notifier tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("rider_notifier", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("rider_notifier")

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
        sent = failed = 0

        async with self._sessions() as db:
            if not await self._owns(db):
                return {"sent": 0, "failed": 0}

            rows = (
                await db.execute(
                    select(DeliveryRun)
                    .where(
                        DeliveryRun.status == RunStatus.offered,
                        # Never messaged, and not already abandoned to a human.
                        DeliveryRun.message_id.is_(None),
                        DeliveryRun.failed_at.is_(None),
                    )
                    .order_by(DeliveryRun.created_at)
                    .limit(self._batch)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()

            for run in rows:
                try:
                    if await self._send(db, run):
                        sent += 1
                    else:
                        failed += 1
                except Exception:  # noqa: BLE001 — one rider must not stop the rest
                    log.exception("rider notification failed for run %s", run.id)
                    failed += 1
            await db.commit()

        self.sent_count += sent
        self.failed_count += failed
        return {"sent": sent, "failed": failed}

    async def _send(self, db: AsyncSession, run: DeliveryRun) -> bool:
        order = await db.get(Order, run.order_id)
        restaurant = await db.get(Restaurant, run.restaurant_id)
        if order is None or restaurant is None:  # pragma: no cover — FKs cascade
            return False

        if not run.partner_phone:
            return self._abandon(run, "the run has no rider number")

        try:
            channel = self._channel or platform_channel()
        except NoPlatformSender as exc:
            # ⚠️ NOT AN ATTEMPT, AND NOT A FAILURE ON THIS RUN. Nothing was
            # sent and nothing is wrong with the order — the deployment is
            # unconfigured, and burning attempts against it would abandon every
            # run to a human for a reason a human already has to fix once.
            log.error("cannot notify riders: %s", exc)
            return False

        token = runs.mint_link(run)
        try:
            run.message_id = await channel.send(
                message_for(run, order, restaurant, token)
            )
        except SendError as exc:
            run.last_error = str(exc)[:500]
            # Permanent means Meta will refuse this identically forever — a
            # number that cannot receive, a template that does not exist. The
            # same split `app/delivery/base.py` draws, and retrying it is
            # spending a round trip to be told so again.
            if getattr(exc, "permanent", False):
                return self._abandon(run, str(exc))
            # A fresh token next time: this one has been through a request that
            # went wrong, and reusing it buys nothing.
            run.token_hash = None
            log.warning("rider notification for run %s deferred: %s", run.id, exc)
            return False

        # ⚠️ `accepted_at` MEANS QUEUED, NOT DELIVERED, and the distinction cost
        # an hour on 2026-08-27 when a WABA with no currency configured accepted
        # every send and dropped all of them. `delivered_msg_at` is set only by
        # a status webhook. See `app/models/login_code.py`.
        run.accepted_at = _now()
        run.last_error = None
        log.info(
            "rider notified for order %s (run %s), message %s",
            order.code, run.id, run.message_id,
        )
        return True

    def _abandon(self, run: DeliveryRun, reason: str) -> bool:
        """Stop trying, and leave the evidence where a human will find it.

        The run stays `offered` rather than becoming `cancelled`: the order is
        genuinely still waiting for somebody to carry it, and the console's
        "Send to rider" button is exactly the human answer this needs.
        """
        run.failed_at = _now()
        run.last_error = reason[:500]
        run.token_hash = None
        log.warning("giving up on notifying run %s: %s", run.id, reason)
        return False
