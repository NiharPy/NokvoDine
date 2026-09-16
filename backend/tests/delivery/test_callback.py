"""The courier callback: who may reach it, and what one delivery may do twice.

⚠️ IDEMPOTENCY IS THE FEATURE HERE, not a nicety. The route acks first and
processes after — which is the only way to survive a provider that retries
anything slower than a fast 200 — so a redelivered callback is the NORMAL case,
not an edge one. `app/delivery/status.py` answers it from the row's own status
rather than from a table of seen event ids.

And the authentication, for the same reason `tests/channels/test_webhooks.py`
leads with it: this is an endpoint a stranger on the internet can reach.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import delivery as delivery_api
from app.core.config import settings
from app.core.db import get_session
from app.delivery.status import apply_status
from app.models.delivery import CourierProvider, CourierStat, DeliveryStatus
from app.models.order import OrderStatus
from sqlalchemy import select

SECRET = "uber-signing-key"
TOKEN = "callback-tok"


def callback(delivery_id="del_xyz", status="pickup_complete", **extra):
    return {
        "kind": "event.delivery_status",
        "delivery_id": delivery_id,
        "status": status,
        "data": {"id": delivery_id, "status": status, **extra},
    }


@pytest.fixture
def client(monkeypatch, db):
    """A bare app with only the courier route.

    Not `app.main:app` — importing that starts six background loops and opens
    the real engine, none of which this suite is about.

    ⚠️ IT NEEDS A SESSION NOW. The route reads `courier_accounts` to resolve a
    per-account callback token, so a request that is NOT the platform token
    touches the database before it can be refused.
    """
    monkeypatch.setattr(settings, "delivery_callback_token", TOKEN)
    monkeypatch.setattr(settings, "uber_webhook_secret", "")

    api = FastAPI()
    api.include_router(delivery_api.router)
    api.dependency_overrides[get_session] = lambda: db
    return AsyncClient(transport=ASGITransport(app=api), base_url="http://test")


@pytest.fixture
def captured(monkeypatch):
    calls: list[tuple[CourierProvider, dict]] = []

    async def _fake(provider, payload, restaurant_id=None):
        calls.append((provider, payload, restaurant_id))

    monkeypatch.setattr(delivery_api, "handle_callback", _fake)
    return calls


# ---------------------------------------------------------- authentication


async def test_a_correct_path_token_is_accepted(client, captured):
    async with client as http:
        response = await http.post(
            f"/api/webhooks/delivery/uber_direct/{TOKEN}", json=callback()
        )
    assert response.status_code == 200
    assert response.text == "EVENT_RECEIVED"
    assert captured[0][0] is CourierProvider.uber_direct


async def test_a_wrong_path_token_is_refused(client, captured):
    async with client as http:
        response = await http.post(
            "/api/webhooks/delivery/uber_direct/guessed", json=callback()
        )
    assert response.status_code == 403
    assert captured == []


async def test_an_unset_token_refuses_everything(client, captured, monkeypatch):
    """⚠️ AN EMPTY SECRET IS NEVER "CHECKING IS OFF".

    The lesson `webhooks.py` records: the Meta signature check used to return
    True whenever the secret was unset, and the secret *was* unset, on an
    endpoint already exposed through a public tunnel.
    """
    monkeypatch.setattr(settings, "delivery_callback_token", "")
    async with client as http:
        response = await http.post(
            "/api/webhooks/delivery/uber_direct/", json=callback()
        )
    assert response.status_code in (404, 503)
    assert captured == []


async def test_an_unknown_provider_is_a_404(client, captured):
    async with client as http:
        response = await http.post(
            f"/api/webhooks/delivery/dunzo/{TOKEN}", json=callback()
        )
    assert response.status_code == 404
    assert captured == []


async def test_a_configured_signature_is_verified(client, captured, monkeypatch):
    monkeypatch.setattr(settings, "uber_webhook_secret", SECRET)
    body = json.dumps(callback()).encode()
    good = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()

    async with client as http:
        bad = await http.post(
            f"/api/webhooks/delivery/uber_direct/{TOKEN}",
            content=body,
            headers={"X-Postmates-Signature": "0" * 64},
        )
        ok = await http.post(
            f"/api/webhooks/delivery/uber_direct/{TOKEN}",
            content=body,
            headers={"X-Postmates-Signature": good},
        )

    assert bad.status_code == 403
    assert ok.status_code == 200
    assert len(captured) == 1


async def test_a_malformed_body_still_gets_its_ack(client, captured):
    """The ack has to go out regardless — anything else earns a retry storm for
    a payload no retry will fix."""
    async with client as http:
        response = await http.post(
            f"/api/webhooks/delivery/uber_direct/{TOKEN}", content=b"{not json"
        )
    assert response.status_code == 200
    assert captured[0][1] == {}


# --------------------------------------------------------------- the handler


@pytest.fixture
def sessioned(monkeypatch, sessions):
    """Point the handler's own session factory at the test database.

    It deliberately does not reuse the request's session: FastAPI finalises
    `yield` dependencies before background tasks run, so that would be a
    use-after-close.
    """
    monkeypatch.setattr(delivery_api, "SessionLocal", sessions)


async def test_a_callback_advances_the_delivery(
    db, sessioned, restaurant, order, delivery
):
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct,
        callback(status="pickup", courier={"name": "Ravi"}),
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.assigned
    assert row.courier_name == "Ravi"


async def test_a_redelivered_callback_changes_nothing_the_second_time(
    db, sessioned, restaurant, order, delivery
):
    """The normal consequence of acking first, not an edge case."""
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    for _ in range(3):
        await delivery_api.handle_callback(
            CourierProvider.uber_direct, callback(status="delivered")
        )

    await db.refresh(row)
    assert row.status is DeliveryStatus.delivered
    stat = (
        await db.execute(
            select(CourierStat).where(CourierStat.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    # THE ASSERTION THAT MATTERS: three callbacks, one delivery in the books.
    assert stat.delivered == 1


async def test_a_late_callback_cannot_walk_a_delivery_backwards(
    db, sessioned, restaurant, order, delivery
):
    """Retries interleave. A `pickup` arriving after `delivered` is noise, and
    a console that showed "driver on the way" for a delivered order would be
    lying to a kitchen."""
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.delivered,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct, callback(status="pickup")
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.delivered


async def test_a_callback_for_an_unknown_delivery_is_dropped(
    db, sessioned, restaurant, order, delivery
):
    """Not ours, or ours from before a database reset. Raising would earn a
    retry for something no retry fixes."""
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct, callback(delivery_id="del_someone_else")
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.booked


async def test_a_courier_location_update_is_not_a_status_change(
    db, sessioned, restaurant, order, delivery
):
    """`event.courier_update` carries a live driver location. Rendering it is a
    frontend project; reading it as a status would move the delivery on news
    that says nothing about it."""
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct,
        {"kind": "event.courier_update", "delivery_id": "del_xyz",
         "location": {"lat": 17.4, "lng": 78.4}},
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.booked


# ----------------------------------------------------- what it may touch


async def test_pickup_moves_the_order_out_for_delivery(
    db, sessioned, restaurant, order, delivery
):
    """The food is physically on a bike, and `out_for_delivery` is the word for
    that. Through `set_status`, never a direct write — the shortcut
    `SLASweeper._auto_cancel` takes is the reason it is on README's list of
    things that will silently not fire."""
    placed = await order(restaurant)
    await delivery(
        placed,
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct, callback(status="pickup_complete")
    )

    await db.refresh(placed)
    assert placed.status is OrderStatus.out_for_delivery


async def test_delivered_does_not_complete_the_order(
    db, sessioned, restaurant, order, delivery
):
    """⚠️ THE COURIER DOES NOT WRITE THE RESTAURANT'S BOOKS.

    `app/models/order.py:72` derives `COUNTED` — revenue, order counts,
    popularity — from `OrderStatus`. A third party saying "dropped off" must
    not be what closes an order's revenue line; completion stays a human's
    word, and there is no settlement path behind it either.
    """
    placed = await order(restaurant)
    await delivery(
        placed,
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct, callback(status="delivered")
    )

    await db.refresh(placed)
    assert placed.status is OrderStatus.preparing


async def test_a_cancelled_delivery_never_cancels_the_order(
    db, sessioned, restaurant, order, delivery
):
    """⚠️ THE ONE THAT WOULD DESTROY REAL FOOD.

    `app/orders/sla.py:39-41`. Cancelling an order mid-cook makes
    `notify.py` tell the diner "You haven't been charged" about a meal that
    exists, and `_CANCELLABLE_FROM` would allow it from `preparing`.
    """
    placed = await order(restaurant)
    row = await delivery(
        placed,
        status=DeliveryStatus.booked,
        provider=CourierProvider.uber_direct,
        external_id="del_xyz",
    )

    await delivery_api.handle_callback(
        CourierProvider.uber_direct, callback(status="canceled")
    )

    await db.refresh(row)
    await db.refresh(placed)
    assert row.status is DeliveryStatus.cancelled
    assert placed.status is OrderStatus.preparing
    assert placed.cancelled_by is None
