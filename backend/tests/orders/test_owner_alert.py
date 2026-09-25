"""Chasing an owner about an order nobody has accepted.

⚠️ THIS IS THE ONLY LAYER THAT REACHES A POCKETED PHONE. The console's chime
needs its tab open and the screen on; a phone with the screen off runs no
JavaScript, so the sound, the banner and the browser notification are equally
silent.

⚠️ AND IT IS A BACKSTOP, NOT A RECEIPT — which is what most of these tests are
about. A kitchen watching the board accepts in seconds and must never be
messaged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.models.order import Order, OrderItem, OrderStatus
from app.orders.owner_alert import OwnerAlerter
from tests.cart.conftest import DINER


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail = fail

    async def send(self, payload: dict) -> str:
        if self.fail:
            raise RuntimeError("meta said no")
        self.sent.append(payload)
        return "wamid.test"


@pytest.fixture(autouse=True)
def _configured(monkeypatch, restaurant):
    monkeypatch.setattr(settings, "platform_phone_number_id", "1288601484342062")
    monkeypatch.setattr(settings, "platform_access_token", "test-token")
    monkeypatch.setattr(settings, "new_order_template", "nokvo_new_order")
    monkeypatch.setattr(settings, "new_order_template_language", "en")
    monkeypatch.setattr(settings, "owner_alert_after_seconds", 90)


async def _order(db, restaurant, menu, *, waited_seconds: int) -> Order:
    """An order at `new`, placed `waited_seconds` ago and never accepted."""
    order = Order(
        restaurant_id=restaurant.id,
        code=f"NDW{waited_seconds:05d}X",
        diner_wa_id=DINER,
        status=OrderStatus.new,
        subtotal_paise=34000,
        tax_paise=1700,
        delivery_paise=3900,
        total_paise=39600,
        is_demo=False,
        created_at=datetime.now(UTC) - timedelta(seconds=waited_seconds),
    )
    order.items = [
        OrderItem(
            menu_item_id=menu["chicken_biryani"].id,
            name="Chicken Biryani",
            price_paise=34000,
            qty=1,
        )
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


async def test_a_fresh_order_is_not_chased(db, sessions, restaurant, menu):
    """⚠️ THE GRACE PERIOD IS THE WHOLE DESIGN. A kitchen watching the board
    accepts in seconds; messaging them costs a conversation and teaches them to
    ignore the one that matters."""
    restaurant.owner_phone = "919876543210"
    await db.commit()
    await _order(db, restaurant, menu, waited_seconds=10)

    channel = Recorder()
    assert await OwnerAlerter(sessions, channel=channel).drain_once() == 0
    assert channel.sent == []


async def test_an_order_left_waiting_is_chased_once(db, sessions, restaurant, menu):
    restaurant.owner_phone = "919876543210"
    await db.commit()
    await _order(db, restaurant, menu, waited_seconds=200)

    channel = Recorder()
    alerter = OwnerAlerter(sessions, channel=channel)
    assert await alerter.drain_once() == 1

    # ⚠️ AND NEVER AGAIN. Without the stamp an order left overnight costs a
    # conversation every thirty seconds.
    assert await alerter.drain_once() == 0
    assert len(channel.sent) == 1


async def test_it_names_the_restaurant_order_total_and_wait(
    db, sessions, restaurant, menu
):
    restaurant.owner_phone = "919876543210"
    await db.commit()
    order = await _order(db, restaurant, menu, waited_seconds=200)

    channel = Recorder()
    await OwnerAlerter(sessions, channel=channel).drain_once()

    body = [p["text"] for p in channel.sent[0]["template"]["components"][0]["parameters"]]
    assert body[0] == restaurant.name
    assert body[1] == order.code
    assert body[2].startswith("₹")
    assert int(body[3]) >= 3


async def test_an_accepted_order_is_never_chased(db, sessions, restaurant, menu):
    """`accepted_at IS NULL` as well as the status, the same belt the SLA
    sweeper wears: an order a kitchen took responsibility for is unreachable
    from here, whatever its status says now."""
    restaurant.owner_phone = "919876543210"
    await db.commit()
    order = await _order(db, restaurant, menu, waited_seconds=200)
    order.accepted_at = datetime.now(UTC)
    await db.commit()

    channel = Recorder()
    assert await OwnerAlerter(sessions, channel=channel).drain_once() == 0


async def test_a_refused_send_is_retried_not_parked(db, sessions, restaurant, menu):
    restaurant.owner_phone = "919876543210"
    await db.commit()
    order = await _order(db, restaurant, menu, waited_seconds=200)

    assert await OwnerAlerter(sessions, channel=Recorder(fail=True)).drain_once() == 0
    fresh = (
        await db.execute(
            select(Order)
            .where(Order.id == order.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert fresh.owner_alerted_at is None

    assert await OwnerAlerter(sessions, channel=Recorder()).drain_once() == 1


async def test_no_owner_phone_is_stamped_rather_than_retried_forever(
    db, sessions, restaurant, menu
):
    """Nothing to send to. Stamped so the loop does not re-read the row forever
    looking for a number that is not coming — the console still shows it."""
    restaurant.owner_phone = None
    await db.commit()
    order = await _order(db, restaurant, menu, waited_seconds=200)

    channel = Recorder()
    assert await OwnerAlerter(sessions, channel=channel).drain_once() == 0
    assert channel.sent == []

    # ⚠️ `populate_existing`, NOT `expire_all`. The loop commits in its own
    # session, so this one still holds the row as it was read before that.
    # Expiring instead marks the attributes stale and the next access attempts
    # lazy IO outside the greenlet — `MissingGreenlet`, not a stale read.
    fresh = (
        await db.execute(
            select(Order)
            .where(Order.id == order.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert fresh.owner_alerted_at is not None


async def test_nothing_sends_without_a_template(
    db, sessions, restaurant, menu, monkeypatch
):
    monkeypatch.setattr(settings, "new_order_template", "")
    restaurant.owner_phone = "919876543210"
    await db.commit()
    await _order(db, restaurant, menu, waited_seconds=200)

    channel = Recorder()
    assert await OwnerAlerter(sessions, channel=channel).drain_once() == 0
    assert channel.sent == []
