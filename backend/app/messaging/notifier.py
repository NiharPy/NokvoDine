"""Draining the notification queue to WhatsApp.

Same shape as `OutboxRelay` and `PreferenceProjector`, and started beside them:
`FOR UPDATE SKIP LOCKED`, a bounded batch, backoff when idle. The third loop of
this kind, which is a sign the pattern is right rather than that it is repeated.

TWO RULES THAT ARE ABOUT META'S POLICY, NOT ABOUT US

**The 24-hour customer service window.** Free-form messages are permitted only
within 24 hours of the diner's last inbound message; outside it, only templates
approved in advance. Attempting a send outside the window earns a rejection, and
repeated policy violations put the WhatsApp integration — the thing the whole
product runs on — at risk.

So outside the window a notification is marked `skipped_window` and **never
attempted**. It stays in the log, visible and countable, which is what makes the
gap something you can measure rather than a silence.

The data for that check already existed: `processed_messages.received_at`
records every inbound delivery for idempotency, so `MAX(received_at)` per diner
*is* the window. No new tracking, no new table.

**Opt-out is honoured here too.** `STOP` is checked by `agent.py` on the inbound
path; an outbound loop that ignored it would send to someone who has
unsubscribed, which README §5 calls out as exactly what App Review is assessing.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import (
    NOTIFICATIONS_PENDING,
    beat,
    capture_loop_error,
    due,
    register_loop,
)
from app.channels import payloads, registry
from app.channels.base import Channel, SendError
from app.messaging.gate import paused as bot_paused, record_sent as record_bot_sent
from app.models.messaging import ProcessedMessage
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)

log = logging.getLogger("nokvo.messaging.notifier")

# Meta's customer service window. Shortened slightly from the true 24h so a
# message queued at 23h59m does not lose the race between this check and the
# send itself.
WINDOW = timedelta(hours=23, minutes=45)

MAX_ATTEMPTS = 5


class Notifier:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        channel: Channel | None = None,
        *,
        batch_size: int = 20,
        idle_seconds: float = 3.0,
    ) -> None:
        self._sessions = session_factory
        # `channel` overrides per-tenant resolution for EVERY row. Only a test
        # seam and a single-tenant deployment want that; in production it is
        # None and each notification is sent by its own restaurant's provider.
        self._channel = channel
        self._batch = batch_size
        self._idle = idle_seconds
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.sent_count = 0
        self.skipped_count = 0
        self.failed_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        # No credential check at startup any more, and its absence is the
        # point: there is no longer one process-wide token to be missing.
        # Each notification is sent by ITS OWN restaurant's provider, resolved
        # per row from `whatsapp_accounts`, so "are we configured" is a
        # per-tenant question with a per-tenant answer. A restaurant that has
        # not connected yet gets a NullChannel whose refusal is retryable, so
        # its notifications queue in Postgres and go out when it connects —
        # the same outcome the old warning described, now scoped correctly.
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("notifier", 30.0)
        self._task = asyncio.create_task(self._run(), name="notifier")
        log.info("notifier started")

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
            "notifier stopped (sent=%d skipped=%d failed=%d)",
            self.sent_count, self.skipped_count, self.failed_count,
        )

    async def _run(self) -> None:
        backoff = self._idle
        while not self._stopping.is_set():
            try:
                done = await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("notifier tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("notifier", exc)
                done = 0
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("notifier")

            if done:
                backoff = self._idle
                continue
            await asyncio.sleep(min(backoff, 30.0))
            backoff = min(backoff * 1.5, 30.0)

    # ------------------------------------------------------------------ work
    async def _within_window(self, db, diner_wa_id: str) -> bool:
        """Has this diner messaged us recently enough to be messaged back?

        Reuses `processed_messages`, which already records every inbound
        delivery for idempotency. The newest row for a diner is, by definition,
        the last time they wrote to us.
        """
        last = (
            await db.execute(
                select(func.max(ProcessedMessage.received_at)).where(
                    ProcessedMessage.diner_wa_id == diner_wa_id
                )
            )
        ).scalar_one_or_none()
        if last is None:
            return False
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        return datetime.now(UTC) - last <= WINDOW

    async def drain_once(self) -> int:
        """Send one batch. Returns how many rows reached a terminal state.

        Public so tests drive it deterministically, as `OutboxRelay.drain_once`
        and `PreferenceProjector.drain_once` are.
        """
        async with self._sessions() as db:
            rows = (
                (
                    await db.execute(
                        select(Notification)
                        .where(Notification.status == NotificationStatus.pending)
                        .order_by(Notification.id)
                        .limit(self._batch)
                        .with_for_update(skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            # ⚠️ BEFORE THE EARLY RETURN, so a drained queue reads zero rather
            # than holding the last backlog's value. Same reasoning, and the
            # same partial index (`ix_notifications_pending`), as
            # `OutboxRelay.drain_once`.
            #
            # ⚠️ AND THIS IS THE NUMBER THAT MATTERS MOST ON THIS DASHBOARD.
            # A notification stuck pending is a diner who was never told
            # anything — the exact silence `app/core/observability.py` was
            # written about. Rows held for a paused conversation are counted
            # too, deliberately: they are still diners waiting.
            if due("notifications_pending"):
                NOTIFICATIONS_PENDING.set(
                    await db.scalar(
                        select(func.count())
                        .select_from(Notification)
                        .where(Notification.status == NotificationStatus.pending)
                    )
                    or 0
                )
            if not rows:
                return 0

            handled = 0
            for row in rows:
                if not await self._within_window(db, row.diner_wa_id):
                    # Never attempted. See the module docstring — this is a
                    # policy boundary, not a failure.
                    row.status = NotificationStatus.skipped_window
                    self.skipped_count += 1
                    handled += 1
                    log.info(
                        "notification %s skipped: outside the 24h window",
                        row.event_key,
                    )
                    continue

                # The owner is running this conversation by hand right now.
                # HELD, NOT DROPPED: unlike `skipped_window` above, this row
                # stays `pending` and is retried on a later tick once the
                # pause lifts, because "your order is out for delivery" is not
                # a message that should silently never arrive. Deliberately
                # NOT gated on the console's `bot_enabled` switch — an order
                # already placed is still owed its status even while that
                # switch is off. See `app/messaging/gate.py`.
                if row.restaurant_id is not None and await bot_paused(
                    db, row.restaurant_id, row.diner_wa_id
                ):
                    log.info(
                        "notification %s held: conversation paused", row.event_key
                    )
                    continue

                # PER TENANT. A restaurant on Gupshup and a restaurant on
                # Meta can be draining out of the same batch, which is what
                # makes a restaurant-by-restaurant cutover possible.
                channel = self._channel or await registry.provider_for(
                    db, row.restaurant_id
                )
                try:
                    row.provider_message_id = await channel.send(
                        await self._payload(db, row)
                    )
                except SendError as exc:
                    row.attempts += 1
                    row.last_error = str(exc)[:500]
                    if exc.permanent or row.attempts >= MAX_ATTEMPTS:
                        row.status = NotificationStatus.failed
                        self.failed_count += 1
                        log.error("notification %s giving up: %s", row.event_key, exc)
                        handled += 1
                    else:
                        log.warning(
                            "notification %s failed (attempt %d): %s",
                            row.event_key, row.attempts, exc,
                        )
                    continue
                except Exception as exc:  # noqa: BLE001
                    row.attempts += 1
                    row.last_error = str(exc)[:500]
                    log.exception("unexpected error sending %s", row.event_key)
                    continue

                # Ledgered so an echo of THIS send is never mistaken for
                # the owner replying by hand — see `app/messaging/gate.py`.
                # Same session, same commit below: no second connection.
                await record_bot_sent(db, row.provider_message_id)

                row.status = NotificationStatus.sent
                row.sent_at = datetime.now(UTC)
                self.sent_count += 1
                handled += 1

            await db.commit()
            return handled

    # ------------------------------------------------------- the tracker flow
    #
    # ⚠️ MINTED HERE, AT SEND TIME, AND NOT WHEN THE NOTIFICATION WAS QUEUED.
    # Only the HMAC of a tracking token is stored, so the plaintext cannot be
    # recovered later — putting the link in `notifications.body` at queue time
    # would mean a live bearer token sitting in a table, which is exactly what
    # `app/self_delivery/tokens.py` is written to avoid. So the link is created
    # in the moment it is handed over, the same way a rider's is.
    #
    # ⚠️ THE FLOW REPLACES THE TEXT; IT DOES NOT ACCOMPANY IT. One message, one
    # notification row, one `provider_message_id` — a second send here would
    # leave the retry logic above with two things to be idempotent about and
    # only one column to remember them in.
    #
    # EVERY REASON TO FALL BACK IS A NORMAL STATE, NOT AN ERROR: no flow
    # provisioned on this WABA, an order that has since been deleted, a
    # restaurant whose account was never onboarded. The diner gets the plain
    # text they would have got before this flow existed.

    async def _payload(self, db, row) -> dict:
        """What actually goes on the wire for one notification."""
        if row.kind is NotificationKind.order_paid and row.order_code:
            # ⚠️ THE BUTTON RIDES THE CONFIRMATION RATHER THAN FOLLOWING IT.
            # A second message offering to cancel would arrive after the one
            # that says the order is placed, and reads as the platform having
            # second thoughts. It is also the only moment the window is
            # certainly still open: this row is written on `pending_payment ->
            # new`, and the kitchen has not seen the order before it.
            from app.chat.render import order_cancel_button

            payload = order_cancel_button(row.order_code, row.body)
            payload["to"] = row.diner_wa_id
            return payload
        if row.kind is not NotificationKind.order_preparing:
            return payloads.text(row.diner_wa_id, row.body)

        flow = await self._tracker(db, row)
        return flow if flow is not None else payloads.text(
            row.diner_wa_id, row.body
        )

    async def _tracker(self, db, row) -> dict | None:
        """The order tracker as a Flow, or None to send plain text."""
        from app.chat import tracking_flow

        if row.restaurant_id is None:
            return None
        return await tracking_flow.offer(
            db, row.restaurant_id, row.diner_wa_id, row.order_code, row.body,
        )
