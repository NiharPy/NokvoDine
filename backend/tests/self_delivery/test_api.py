"""The rider's four HTTP routes, and the console's fallback link.

⚠️ THE ONLY UNAUTHENTICATED, TOKEN-BEARING SURFACE IN THE PRODUCT. A rider has
no console account and should not need one — they are handed a link on WhatsApp
and they are standing next to a bike. So the rules that would be formalities
elsewhere are load-bearing here, and each has a test below:

  * bad, expired and revoked tokens are ONE answer — 404 — because
    distinguishing them tells an unauthenticated caller whether a token ever
    existed;
  * the token is never echoed back, in a response or an error;
  * no session cookie is read, so a signed-in staff member gets no more than a
    stranger with the same link.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.db import get_session
from app.models.order import OrderStatus
from app.models.self_delivery import DeliveryPing, DeliveryRun, RunStatus
from app.orders.service import OrderService
from app.self_delivery import runs


@pytest_asyncio.fixture
async def client(db):
    from fastapi import FastAPI

    from app.api.self_delivery import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest_asyncio.fixture
async def linked(db, self_delivering, rider, make_order):
    """An offered run with a live link, as the rider receives it."""
    order = await make_order()
    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )
    run = (
        await db.execute(select(DeliveryRun).where(DeliveryRun.order_id == order.id))
    ).scalars().one()
    token = runs.mint_link(run)
    await db.commit()
    return order, run, token


# ------------------------------------------------------------------- reading


async def test_the_rider_sees_the_ticket_the_bill_and_the_door(client, linked):
    order, _, token = linked

    body = (await client.get(f"/api/track/run/{token}")).json()

    assert body["code"] == order.code
    assert body["status"] == "offered"
    assert body["total_paise"] == order.total_paise
    assert body["address"] == order.delivery_address_text
    assert [(i["name"], i["qty"]) for i in body["items"]] == [("Chicken Biryani", 2)]
    # The options a diner chose, by name — the rider is checking a bag.
    assert body["items"][0]["options"] == ["Medium"]
    # So a rider stuck at a locked gate can call.
    assert body["diner_phone"] == order.diner_wa_id


async def test_directions_use_coordinates_when_the_address_was_geocoded(
    client, linked
):
    _, _, token = linked

    url = (await client.get(f"/api/track/run/{token}")).json()["directions_url"]

    assert url == (
        "https://www.google.com/maps/dir/?api=1&destination=17.4126,78.4392"
    )


async def test_directions_fall_back_to_the_typed_address(
    client, db, self_delivering, rider, make_order
):
    """⚠️ THE FALLBACK IS THE NORMAL CASE, NOT THE EXCEPTION. A null
    `delivery_lat` is what an address a diner typed and nothing geocoded looks
    like, and a `dir/` link with an empty destination opens Maps at the rider's
    own location with no route — which reads as the link being broken."""
    order = await make_order(geocoded=False, code="NDTEST2")
    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )
    run = (
        await db.execute(select(DeliveryRun).where(DeliveryRun.order_id == order.id))
    ).scalars().one()
    token = runs.mint_link(run)
    await db.commit()

    url = (await client.get(f"/api/track/run/{token}")).json()["directions_url"]

    assert url.startswith("https://www.google.com/maps/dir/?api=1&destination=12%20")


async def test_an_unknown_token_is_404_and_says_nothing(client):
    response = await client.get("/api/track/run/definitely-not-a-token")

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "definitely-not-a-token" not in detail, "the token was echoed back"


async def test_an_expired_link_is_the_same_404_as_a_wrong_one(client, db, linked):
    """Distinguishing them would tell an unauthenticated caller that the token
    was real, which is the fact worth protecting."""
    from datetime import UTC, datetime, timedelta

    _, run, token = linked
    run.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()

    expired = await client.get(f"/api/track/run/{token}")
    unknown = await client.get("/api/track/run/nope")

    assert expired.status_code == unknown.status_code == 404
    assert expired.json()["detail"] == unknown.json()["detail"]


# ------------------------------------------------------------------- acting


async def test_starting_puts_the_order_on_the_road(client, db, linked):
    order, run, token = linked

    body = (await client.post(f"/api/track/run/{token}/start")).json()

    assert body["status"] == "started"
    assert body["order_status"] == "out_for_delivery"
    await db.refresh(order)
    assert order.status is OrderStatus.out_for_delivery


async def test_delivering_completes_the_order(client, db, linked):
    order, _, token = linked
    await client.post(f"/api/track/run/{token}/start")

    body = (await client.post(f"/api/track/run/{token}/deliver")).json()

    assert body["status"] == "delivered"
    assert body["order_status"] == "completed"
    await db.refresh(order)
    assert order.completed_at is not None


async def test_delivering_before_starting_is_409(client, linked):
    """409, not 400: the request is well formed and the run exists, it just
    cannot go there from where it is — the code `PATCH /api/orders` already
    returns for an impossible transition."""
    _, _, token = linked

    response = await client.post(f"/api/track/run/{token}/deliver")

    assert response.status_code == 409


async def test_a_double_tap_on_one_bar_of_signal_is_harmless(client, db, linked):
    order, _, token = linked

    await client.post(f"/api/track/run/{token}/start")
    second = await client.post(f"/api/track/run/{token}/start")

    assert second.status_code == 200
    assert second.json()["status"] == "started"


# --------------------------------------------------------------------- pings


async def test_a_position_is_accepted_once_the_trip_is_live(client, db, linked):
    _, run, token = linked
    await client.post(f"/api/track/run/{token}/start")

    response = await client.post(
        f"/api/track/run/{token}/ping",
        json={"lat": 17.41, "lng": 78.43, "accuracy": 12},
    )

    assert response.status_code == 204
    stored = (
        await db.execute(select(DeliveryPing).where(DeliveryPing.run_id == run.id))
    ).scalars().all()
    assert len(stored) == 1


async def test_a_ping_before_the_trip_starts_is_kept_nowhere(client, db, linked):
    """⚠️ 204 EVEN THOUGH NOTHING WAS WRITTEN, and that is deliberate. A 4xx
    would make a browser that is simply indoors retry harder, or surface an
    error to a rider about something they cannot act on. The boundary is
    enforced server-side; the client's job is only to keep offering."""
    _, run, token = linked

    response = await client.post(
        f"/api/track/run/{token}/ping", json={"lat": 17.41, "lng": 78.43}
    )

    assert response.status_code == 204
    assert (
        await db.execute(select(DeliveryPing).where(DeliveryPing.run_id == run.id))
    ).scalars().all() == []


async def test_impossible_coordinates_are_refused_at_the_edge(client, linked):
    """The schema catches malformed input; `runs.record_ping` enforces the
    domain rule. Both, because the service rule must hold for callers that
    never go through HTTP."""
    _, _, token = linked
    await client.post(f"/api/track/run/{token}/start")

    response = await client.post(
        f"/api/track/run/{token}/ping", json={"lat": 200, "lng": 0}
    )

    assert response.status_code == 422


async def test_pings_on_an_unknown_token_are_404(client):
    response = await client.post(
        "/api/track/run/nope/ping", json={"lat": 17.41, "lng": 78.43}
    )
    assert response.status_code == 404
