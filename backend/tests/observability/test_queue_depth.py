"""The queue-depth gauges, and the loop that had no heartbeat.

⚠️ ALL THREE GAUGES WERE DECLARED AND NEVER SET. `nokvo_outbox_pending` had an
alert rule — `OutboxBacklog` — watching a gauge pinned at zero forever, which
is an alert that reports "the outbox is fine" with equal confidence whether it
is fine or whether the relay died last Tuesday.

⚠️ AND THE INBOX WORKER WAS THE FOURTEENTH LOOP WITH THIRTEEN HEARTBEATS.
`app/core/observability.py` names the notifier — the OUTBOUND half — as the
example of a loop whose death is a silence. The INBOUND half was missing from
that list entirely: if `InboxWorker._run` dies, Meta's webhooks still get their
200, rows still land in `inbound_messages`, and nobody is ever answered.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import observability as obs

from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def fresh_samples():
    """⚠️ `due()` IS A PROCESS-WIDE THROTTLE, so one test's sample would stop
    the next test's gauge from ever being written. Cleared on both sides."""
    obs.forget_samples()
    yield
    obs.forget_samples()


@pytest.fixture
def sessions(db: AsyncSession):
    """The loops take a factory; the fixture owns one session. Same shape as
    `tests/orders/test_relay.py`, so both see one SQLite database."""

    class _Factory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return db

                async def __aexit__(self_inner, *exc):
                    return False

            return _Ctx()

    return _Factory()


def _gauge(name: str) -> float | None:
    return obs.REGISTRY.get_sample_value(name)


async def _place(db, restaurant, menu):
    from app.cart.service import CartService
    from app.orders.service import OrderService

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    return await OrderService(db).place_order(restaurant.id, DINER)


# ------------------------------------------------------------------ outbox


async def test_the_outbox_gauge_reports_the_backlog_and_then_zero(
    sessions, db, restaurant, menu
):
    """⚠️ MEASURED BEFORE THE EARLY RETURN, WHICH IS THE WHOLE POINT.

    A gauge written only on a tick that found work can rise and never fall —
    the last backlog's value stays on the dashboard forever after it cleared,
    and `OutboxBacklog` stays firing on a relay that is perfectly healthy.
    """
    from app.events.publisher import LogPublisher
    from app.events.relay import OutboxRelay

    await _place(db, restaurant, menu)
    relay = OutboxRelay(sessions, LogPublisher())

    assert await relay.drain_once() == 1
    assert _gauge("nokvo_outbox_pending") == 1, "the row waiting at tick start"

    obs.forget_samples()
    assert await relay.drain_once() == 0
    assert _gauge("nokvo_outbox_pending") == 0, "a drained outbox must read zero"


async def test_the_outbox_gauge_is_throttled_rather_than_counted_every_tick(
    sessions, db, restaurant, menu
):
    """⚠️ THE RELAY TICKS EVERY TWO SECONDS UNDER LOAD.

    A `COUNT(*)` per tick would mean the busiest moment on the platform is also
    when monitoring adds the most database work. `due()` holds it to the scrape
    interval — so a second tick inside the window must not re-measure.
    """
    from app.events.publisher import LogPublisher
    from app.events.relay import OutboxRelay

    relay = OutboxRelay(sessions, LogPublisher())
    await relay.drain_once()
    assert _gauge("nokvo_outbox_pending") == 0

    # A backlog appears, and a tick inside the throttle window must NOT pick it
    # up — the staleness is bounded by the scrape interval, deliberately.
    await _place(db, restaurant, menu)
    await relay.drain_once()
    assert _gauge("nokvo_outbox_pending") == 0, "still inside the throttle window"

    obs.forget_samples()
    await _place(db, restaurant, menu)
    await relay.drain_once()
    assert _gauge("nokvo_outbox_pending") > 0, "the window reopened"


# ----------------------------------------------------------- notifications


async def test_the_notification_gauge_reports_unsent_diners(
    sessions, db, restaurant
):
    """The number this dashboard exists for: people who were told nothing."""
    from datetime import UTC, datetime, timedelta

    from app.messaging.notifier import Notifier
    from app.models.messaging import MessageStatus, ProcessedMessage
    from app.models.notification import Notification, NotificationKind

    db.add(
        ProcessedMessage(
            provider_message_id="wamid.GAUGE",
            diner_wa_id=DINER,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    db.add(
        Notification(
            event_key=Notification.key_for(
                "ND900001", NotificationKind.order_preparing
            ),
            diner_wa_id=DINER,
            restaurant_id=restaurant.id,
            order_code="ND900001",
            kind=NotificationKind.order_preparing,
            body="your order is cooking",
        )
    )
    await db.commit()

    class _Sender:
        name = "stub"

        async def send(self, payload):
            return "wamid.OUT"

        async def mark_read(self, message_id):
            return None

    notifier = Notifier(sessions, _Sender())
    assert await notifier.drain_once() == 1
    assert _gauge("nokvo_notifications_pending") == 1

    obs.forget_samples()
    assert await notifier.drain_once() == 0
    assert _gauge("nokvo_notifications_pending") == 0


# ------------------------------------------------------------------- inbox


async def test_the_inbox_worker_registers_a_heartbeat(monkeypatch):
    """⚠️ REGISTERED BEFORE THE TASK EXISTS.

    A loop that dies on its first tick must be a STALE heartbeat, not a missing
    series — an alert cannot fire on a metric that was never created. That
    argument is made in `register_loop`; this pins that the inbox obeys it.
    """
    from app.core import crypto
    from app.core.config import settings
    from app.messaging.inbox import INTERVAL, LOOP, InboxWorker

    monkeypatch.setattr(settings, "inbound_queue_enabled", True)
    monkeypatch.setattr(settings, "voice_ordering_enabled", False)
    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    obs.forget_loops()

    worker = InboxWorker(lambda: None)
    try:
        await worker.start()
        assert (
            obs.REGISTRY.get_sample_value(
                "nokvo_loop_interval_seconds", {"loop": LOOP}
            )
            == INTERVAL
        )
        assert obs.REGISTRY.get_sample_value(
            "nokvo_loop_heartbeat_seconds", {"loop": LOOP}
        )
        assert not obs.stale_loops(), "a loop that just started is not stale"
    finally:
        worker.stopping.set()
        if worker.task:
            worker.task.cancel()
        obs.forget_loops()
        crypto.reset_cache()


async def test_a_disabled_inbound_queue_registers_nothing(monkeypatch, caplog):
    """⚠️ NO HEARTBEAT FOR A LOOP THAT WAS NEVER MEANT TO RUN.

    `INBOUND_QUEUE_ENABLED=false` is a choice, not a fault, and registering it
    would make `/ready` permanently 503 on a deployment that is working as
    configured. But it must not be SILENT either — returning with no log line
    meant a mistyped variable looked exactly like a healthy boot.
    """
    import logging

    from app.core.config import settings
    from app.messaging.inbox import LOOP, InboxWorker

    monkeypatch.setattr(settings, "inbound_queue_enabled", False)
    monkeypatch.setattr(settings, "voice_ordering_enabled", False)
    obs.forget_loops()

    with caplog.at_level(logging.WARNING, logger="nokvo.inbox"):
        await InboxWorker(lambda: None).start()

    # ⚠️ ASSERTED AGAINST `stale_loops`, NOT THE PROMETHEUS GAUGE, and the
    # difference is real: `forget_loops` is a test seam over the in-process
    # dict `/ready` reads, while a gauge label set once stays in the registry
    # for the life of the process. The dict is the thing that decides whether
    # this deployment is reported degraded.
    #
    # Far enough into the future that any registered loop would be stale.
    assert LOOP not in obs.stale_loops(now=time.time() + 10_000), (
        "a loop that is switched off must not look like a dead one — "
        "/ready would be permanently 503 on a correctly configured deployment"
    )
    assert "inbound queue disabled" in caplog.text
    obs.forget_loops()


async def test_the_inbound_gauge_counts_rows_not_conversations(
    sessions, db, restaurant, monkeypatch
):
    """⚠️ THE BACKLOG, NOT THE NUMBER OF BUSY CONVERSATIONS.

    `drain_once` selects the OLDEST waiting message per partition, so the
    length of that result is a count of conversations. Ten diners with fifty
    queued messages each would have read as 10.
    """
    from app.core import crypto
    from app.core.config import settings
    from app.messaging.inbox import InboxWorker, enqueue, envelope
    from app.models.whatsapp import ChannelProvider

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    try:
        for index in range(3):
            await enqueue(
                db,
                envelope(
                    "phone-1",
                    {
                        "id": f"wamid.Q{index}",
                        "from": DINER,
                        "type": "text",
                        "text": {"body": "hello"},
                    },
                ),
                ChannelProvider.gupshup,
            )

        worker = InboxWorker(sessions)
        # `_process` is the chat pipeline; this test is about the measurement
        # taken before any of it runs.
        monkeypatch.setattr(worker, "_process", lambda identifier: _noop())
        await worker.drain_once()

        assert _gauge("nokvo_inbound_pending") == 3, (
            "three queued messages in one conversation is a backlog of three"
        )
    finally:
        crypto.reset_cache()


async def _noop():
    return None
