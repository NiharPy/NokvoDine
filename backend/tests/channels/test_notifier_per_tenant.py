"""Outbound notifications go out through each restaurant's OWN provider.

`Notifier` used to hold a single sender built from process environment
variables, which is single-tenant by construction: every restaurant's order
updates would have gone out from one number, on one provider, with one token.
This is the test that the queue is drained per tenant instead — and that two
restaurants on two different providers drain out of the same batch, which is
what a restaurant-by-restaurant cutover actually requires.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.channels import registry
from app.messaging.notifier import Notifier
from app.models.messaging import MessageStatus, ProcessedMessage
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)
from app.models.whatsapp import ChannelProvider

DINER_A = "919000000001"
DINER_B = "919000000002"


async def _inbound(db, wa_id: str) -> None:
    """A recorded inbound message — what opens the 24h window."""
    db.add(
        ProcessedMessage(
            provider_message_id=f"wamid.IN.{wa_id}",
            diner_wa_id=wa_id,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(minutes=5),
        )
    )
    await db.commit()


async def _queue(db, restaurant_id: int, wa_id: str, code: str, body: str):
    row = Notification(
        event_key=Notification.key_for(code, NotificationKind.order_preparing),
        diner_wa_id=wa_id,
        restaurant_id=restaurant_id,
        order_code=code,
        kind=NotificationKind.order_preparing,
        body=body,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


class RecordingChannel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.sent: list[tuple[str, str]] = []

    @property
    def configured(self) -> bool:
        return True

    async def send(self, payload: dict) -> str:
        self.sent.append((payload["to"], payload["text"]["body"]))
        return f"wamid.{self.name}{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:
        return None


async def test_two_tenants_drain_through_their_own_providers(
    db, sessions, restaurant, other_restaurant, make_account, monkeypatch
):
    """The whole reason the notifier changed.

    One restaurant on Gupshup, one on Meta, both with a queued notification, in
    a single batch. If the notifier held one sender this could not work, and
    the cutover would have to move every restaurant at once.
    """
    await make_account(restaurant, provider=ChannelProvider.gupshup)
    await make_account(other_restaurant, provider=ChannelProvider.meta_cloud)

    await _inbound(db, DINER_A)
    await _inbound(db, DINER_B)
    await _queue(db, restaurant.id, DINER_A, "ND900001", "biryani is cooking")
    await _queue(db, other_restaurant.id, DINER_B, "ND900002", "pizza is cooking")

    gupshup = RecordingChannel("GS")
    meta = RecordingChannel("META")
    by_restaurant = {restaurant.id: gupshup, other_restaurant.id: meta}

    async def _provider_for(session, restaurant_id):
        return by_restaurant[restaurant_id]

    monkeypatch.setattr(registry, "provider_for", _provider_for)

    assert await Notifier(sessions).drain_once() == 2

    assert gupshup.sent == [(DINER_A, "biryani is cooking")]
    assert meta.sent == [(DINER_B, "pizza is cooking")]


async def test_an_unconnected_restaurant_queues_rather_than_fails(
    db, sessions, restaurant, crypto_key
):
    """No `whatsapp_accounts` row means the notification WAITS.

    `NullChannel` raises a non-permanent SendError, so the row stays pending
    and goes out when the restaurant connects. Parking it would mean a
    restaurant that onboarded an hour later never received its backlog.
    """
    await _inbound(db, DINER_A)
    row = await _queue(db, restaurant.id, DINER_A, "ND900003", "order accepted")

    await Notifier(sessions).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.pending
    assert row.attempts == 1
    assert "no WhatsApp connection" in row.last_error


async def test_the_window_check_still_applies_per_provider(
    db, sessions, restaurant, make_account, monkeypatch
):
    """Meta's 24-hour rule is policy, and policy does not vary by provider.

    A BSP does not relax it — messaging outside the window through Gupshup is
    the same violation, against the same WABA, with the same consequences.
    """
    await make_account(restaurant, provider=ChannelProvider.gupshup)
    db.add(
        ProcessedMessage(
            provider_message_id="wamid.OLD",
            diner_wa_id=DINER_A,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(hours=30),
        )
    )
    await db.commit()
    row = await _queue(db, restaurant.id, DINER_A, "ND900004", "too late")

    channel = RecordingChannel("GS")

    async def _provider_for(session, restaurant_id):
        return channel

    monkeypatch.setattr(registry, "provider_for", _provider_for)

    await Notifier(sessions).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.skipped_window
    assert channel.sent == [], "a send was attempted outside the window"


async def test_a_sent_notification_records_the_provider_message_id(
    db, sessions, restaurant, make_account, monkeypatch
):
    """So an outbound message can be traced to a delivery report later."""
    await make_account(restaurant)
    await _inbound(db, DINER_A)
    row = await _queue(db, restaurant.id, DINER_A, "ND900005", "on its way")

    channel = RecordingChannel("GS")
    monkeypatch.setattr(
        registry, "provider_for", lambda s, r: _resolved(channel)
    )

    await Notifier(sessions).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.sent
    assert row.provider_message_id == "wamid.GS1"


async def _resolved(value):
    return value


async def test_a_notification_whose_restaurant_was_deleted_does_not_crash(
    db, sessions, restaurant
):
    """`Notification.restaurant_id` is ON DELETE SET NULL, so this is reachable."""
    await _inbound(db, DINER_A)
    row = await _queue(db, restaurant.id, DINER_A, "ND900006", "orphaned")
    row.restaurant_id = None
    await db.commit()

    await Notifier(sessions).drain_once()

    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.pending
    assert "no restaurant" in row.last_error


async def test_the_queue_is_untouched_when_nothing_is_pending(db, sessions):
    assert await Notifier(sessions).drain_once() == 0


async def test_notifications_are_ordered_by_id(
    db, sessions, restaurant, make_account, monkeypatch
):
    """A diner's order updates must arrive in the order they happened."""
    await make_account(restaurant)
    await _inbound(db, DINER_A)
    for n, body in enumerate(["accepted", "preparing", "out for delivery"], start=1):
        await _queue(db, restaurant.id, DINER_A, f"ND91000{n}", body)

    channel = RecordingChannel("GS")
    monkeypatch.setattr(registry, "provider_for", lambda s, r: _resolved(channel))

    await Notifier(sessions).drain_once()

    assert [body for _, body in channel.sent] == [
        "accepted", "preparing", "out for delivery"
    ]


async def test_every_pending_row_is_claimed_once(
    db, sessions, restaurant, make_account, monkeypatch
):
    await make_account(restaurant)
    await _inbound(db, DINER_A)
    await _queue(db, restaurant.id, DINER_A, "ND920001", "one")

    channel = RecordingChannel("GS")
    monkeypatch.setattr(registry, "provider_for", lambda s, r: _resolved(channel))

    await Notifier(sessions).drain_once()
    await Notifier(sessions).drain_once()

    assert len(channel.sent) == 1
    remaining = (
        (
            await db.execute(
                select(Notification).where(
                    Notification.status == NotificationStatus.pending
                )
            )
        )
        .scalars()
        .all()
    )
    assert remaining == []
