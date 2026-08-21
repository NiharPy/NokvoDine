"""The notification dispatcher: idempotency, and Meta's 24-hour window.

Two failure modes matter more than the happy path. Messaging a diner twice about
one transition is a visible defect on their phone with no undo, and attempting a
send outside the customer service window is a policy violation against the
platform the entire product depends on.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.messaging.notifier import Notifier
from app.channels.base import SendError
from app.models.messaging import MessageStatus, ProcessedMessage
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)
from tests.cart.conftest import DINER


class StubSender:
    """A `Channel` that records what it was asked to send.

    Speaks the provider-seam interface — `send(payload)` with a Meta-shaped
    dict — rather than the old `send_text(to, body)`. `sent` keeps the
    (recipient, body) pairs the assertions were already written against, so
    what changed here is the interface and not what the tests check.
    """

    def __init__(self, fail_with: SendError | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail_with = fail_with
        self.configured = True

    async def send(self, payload: dict) -> str:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append((payload["to"], payload["text"]["body"]))
        return f"wamid.STUB{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:
        return None


async def _inbound(db, *, hours_ago: float, wa_id: str = DINER):
    """A recorded inbound message — what opens the 24h window."""
    db.add(
        ProcessedMessage(
            provider_message_id=f"wamid.IN{hours_ago}{wa_id}",
            diner_wa_id=wa_id,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        )
    )
    await db.commit()


async def _queue(db, restaurant, *, kind=NotificationKind.order_preparing,
                 code="ND800001", body="your order is cooking"):
    row = Notification(
        event_key=Notification.key_for(code, kind),
        diner_wa_id=DINER,
        restaurant_id=restaurant.id,
        order_code=code,
        kind=kind,
        body=body,
    )
    db.add(row)
    await db.commit()
    return row


# ------------------------------------------------------------- idempotency
async def test_one_transition_cannot_queue_two_messages(db, restaurant):
    """The UNIQUE constraint IS the mechanism. WhatsApp has no idempotency key
    on send, so a duplicate row would be a duplicate message with no undo."""
    await _queue(db, restaurant)
    with pytest.raises(IntegrityError):
        await _queue(db, restaurant)
    await db.rollback()


async def test_a_sent_notification_is_not_sent_again(db, sessions, restaurant):
    await _inbound(db, hours_ago=1)
    await _queue(db, restaurant)

    sender = StubSender()
    notifier = Notifier(sessions, sender)
    assert await notifier.drain_once() == 1
    assert await notifier.drain_once() == 0
    assert len(sender.sent) == 1


async def test_the_event_key_is_derived_not_random(db, restaurant):
    """Two processes deciding the same transition happened must produce the same
    key, or the constraint protects nothing."""
    assert Notification.key_for("ND1", NotificationKind.order_preparing) == (
        Notification.key_for("ND1", NotificationKind.order_preparing)
    )
    assert Notification.key_for("ND1", NotificationKind.order_preparing) != (
        Notification.key_for("ND1", NotificationKind.order_completed)
    )


# ----------------------------------------------------------- the 24h window
async def test_inside_the_window_it_sends(db, sessions, restaurant):
    await _inbound(db, hours_ago=23)
    row = await _queue(db, restaurant)

    sender = StubSender()
    await Notifier(sessions, sender).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.sent
    assert row.provider_message_id
    assert sender.sent == [(DINER, "your order is cooking")]


async def test_outside_the_window_it_is_never_attempted(db, sessions, restaurant):
    """Not a failed send — an unattempted one. Meta rejects out-of-window
    messages, and repeated policy violations put the WhatsApp integration at
    risk, which is the thing the whole product runs on."""
    await _inbound(db, hours_ago=25)
    row = await _queue(db, restaurant)

    sender = StubSender()
    notifier = Notifier(sessions, sender)
    assert await notifier.drain_once() == 1

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.skipped_window
    assert sender.sent == [], "a send was attempted outside the window"
    assert notifier.skipped_count == 1


async def test_a_diner_who_never_wrote_to_us_is_not_messaged(
    db, sessions, restaurant
):
    """No inbound message at all means no window was ever opened."""
    row = await _queue(db, restaurant)

    sender = StubSender()
    await Notifier(sessions, sender).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.skipped_window
    assert sender.sent == []


async def test_the_window_is_per_diner(db, sessions, restaurant):
    """One chatty diner must not open the window for a silent one."""
    await _inbound(db, hours_ago=1, wa_id="919000001111")
    row = await _queue(db, restaurant)

    sender = StubSender()
    await Notifier(sessions, sender).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.skipped_window


# ------------------------------------------------------------------ failure
async def test_a_transient_failure_is_retried(db, sessions, restaurant):
    await _inbound(db, hours_ago=1)
    row = await _queue(db, restaurant)

    notifier = Notifier(sessions, StubSender(SendError("503 upstream")))
    await notifier.drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.pending, "a transient error was given up on"
    assert row.attempts == 1
    assert "503" in (row.last_error or "")


async def test_a_permanent_failure_is_parked_immediately(db, sessions, restaurant):
    """An expired token or a number that cannot receive will not succeed on a
    retry. Retrying forever would bury a genuine outage under noise."""
    await _inbound(db, hours_ago=1)
    row = await _queue(db, restaurant)

    notifier = Notifier(
        sessions, StubSender(SendError("401 token expired", permanent=True))
    )
    await notifier.drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.failed
    assert row.attempts == 1


async def test_a_retried_send_still_sends_only_once(db, sessions, restaurant):
    """The row is the unit of work. Once it is `sent`, no later tick may pick it
    up, however many times the loop runs."""
    await _inbound(db, hours_ago=1)
    await _queue(db, restaurant)

    sender = StubSender()
    notifier = Notifier(sessions, sender)
    for _ in range(5):
        await notifier.drain_once()
    assert len(sender.sent) == 1


async def test_missing_credentials_queue_rather_than_crash(db, sessions, restaurant):
    """An unconnected restaurant must not take down the loop.

    Orders keep flowing and its notifications wait. This used to be about a
    missing process-wide token; it is now about a restaurant with no
    `whatsapp_accounts` row, which is the same failure scoped correctly — and
    `NullChannel` raises a NON-permanent SendError precisely so the row stays
    `pending` rather than being parked and thrown away.
    """
    from app.channels.base import NullChannel

    await _inbound(db, hours_ago=1)
    row = await _queue(db, restaurant)

    notifier = Notifier(sessions, NullChannel("restaurant has no connection"))
    await notifier.drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.pending
    assert row.attempts == 1
