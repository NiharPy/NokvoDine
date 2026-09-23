"""The live half of the diner's page: the trail, the frame, and the stream.

⚠️ THE PRIVACY RULE FROM `test_tracking.py` APPLIES TO EVERYTHING ADDED HERE,
and the first three tests exist to say so. A trail is a worker's movements over
the last few minutes and a stream is that same disclosure held open, so both go
through the same gate a single position does: the run is live, or there is
nothing to serve. A gate that covers `rider_lat` and not `rider_trail` would
have published by the back door exactly what the front door refuses.

⚠️ AND THE FRAME IS NOT A DISCLOSURE, WHICH IS WHY IT IS TESTED FOR SOMETHING
ELSE ENTIRELY. A basemap has nothing drawn on it; what it can be is an open
Google Static Maps proxy billed to us, so `mapframe.accepts` is tested as a
spending control rather than a privacy one.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.db import get_session, get_sessionmaker
from app.models.order import OrderStatus
from app.models.self_delivery import DeliveryRun
from app.orders.service import OrderService
from app.self_delivery import mapframe, runs, tracking

# A door and a kitchen a few kilometres apart in Hyderabad, so the distances
# below are the kind a real delivery produces rather than degenerate ones.
KITCHEN = (17.4435, 78.3772)
DOOR = (17.4256, 78.4011)


@pytest_asyncio.fixture
async def client(db):
    from fastapi import FastAPI

    from app.api.self_delivery import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    # ⚠️ THE STREAM TAKES THE FACTORY, NOT THE SESSION — `app/core/db.py`
    # explains why a response that lasts forty minutes must not hold one open.
    # Overriding only `get_session` would leave it talking to the real engine.
    app.dependency_overrides[get_sessionmaker] = lambda: _one_session(db)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


def _one_session(db):
    """A factory whose `async with` yields the suite's single test session."""

    class Handing:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_):
            return False

    return lambda: Handing()


@pytest_asyncio.fixture
async def tracked(db, self_delivering, rider, make_order):
    order = await make_order()
    order.delivery_lat, order.delivery_lng = DOOR
    self_delivering.latitude, self_delivering.longitude = KITCHEN
    token = tracking.mint_link(order)
    await db.commit()
    return order, token


async def _on_the_road(db, restaurant, order) -> DeliveryRun:
    await OrderService(db).set_status(restaurant.id, order.code, OrderStatus.ready)
    run = (
        await db.execute(select(DeliveryRun).where(DeliveryRun.order_id == order.id))
    ).scalars().one()
    rider_token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, rider_token))
    return run


# --------------------------------------------------------------- the trail


async def test_the_trail_shows_the_way_the_rider_came(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    run = await _on_the_road(db, self_delivering, order)
    for step in range(4):
        await runs.record_ping(
            db, run, lat=17.4400 - step * 0.002, lng=78.3800 + step * 0.002,
            accuracy_m=12.0,
        )

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert len(body["rider_trail"]) == 4
    # Oldest first: the page draws a line from where they were to where they
    # are, and a reversed list draws the arrow backwards.
    assert body["rider_trail"][0]["lat"] == pytest.approx(17.4400)
    assert body["rider_trail"][-1]["lat"] == pytest.approx(17.4340)
    assert body["rider_trail"][-1]["lat"] == pytest.approx(body["rider_lat"])
    # The freshness the page needs to stop claiming a stale dot is live.
    assert body["rider_reported_at"] is not None
    assert body["rider_accuracy_m"] == pytest.approx(12.0)


async def test_the_trail_is_bounded_however_long_the_trip_was(
    client, db, self_delivering, rider, tracked
):
    """A rider stuck in traffic must not hand the diner a half-hour dossier."""
    order, token = tracked
    run = await _on_the_road(db, self_delivering, order)
    for step in range(tracking.TRAIL_POINTS + 15):
        await runs.record_ping(
            db, run, lat=17.4400 + step * 0.0001, lng=78.3800, accuracy_m=9.0
        )

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert len(body["rider_trail"]) == tracking.TRAIL_POINTS


async def test_the_trail_disappears_the_moment_the_trip_ends(
    client, db, self_delivering, rider, tracked
):
    """⚠️ THE SAME LINE `test_tracking.py` HOLDS FOR A SINGLE POSITION.

    A trail is the disclosure a position is, several times over. It cannot
    outlive the trip the rider agreed to just because it arrived in a different
    field.
    """
    order, token = tracked
    run = await _on_the_road(db, self_delivering, order)
    await runs.record_ping(db, run, lat=17.4400, lng=78.3800, accuracy_m=10.0)

    await runs.deliver(db, run)

    body = (await client.get(f"/api/track/order/{token}")).json()
    assert body["rider_trail"] == []
    assert body["rider_reported_at"] is None
    assert body["rider_accuracy_m"] is None


# ---------------------------------------------------------------- the frame


async def test_the_page_is_given_a_frame_to_draw_on(client, tracked):
    order, token = tracked

    body = (await client.get(f"/api/track/order/{token}?w=600&h=340")).json()

    frame = body["map"]
    assert frame is not None
    assert frame["width"] == 600 and frame["height"] == 340
    assert mapframe.MIN_ZOOM <= frame["zoom"] <= mapframe.MAX_ZOOM
    # Both ends of the journey have to be on it before a rider exists, or the
    # first thing the diner sees is a map of nowhere in particular.
    held = mapframe.Frame(
        frame["center_lat"], frame["center_lng"], frame["zoom"],
        frame["width"], frame["height"],
    )
    for point in (DOOR, KITCHEN):
        x, y = mapframe.project(*point, held.zoom)
        cx, cy = mapframe.project(held.center_lat, held.center_lng, held.zoom)
        assert abs(x - cx) <= held.width / 2
        assert abs(y - cy) <= held.height / 2


async def test_an_ungeocoded_address_still_gets_the_kitchen_on_a_map(
    client, db, self_delivering, tracked
):
    """An address a diner typed and nothing geocoded has no pin — the ordinary
    case, per `app/models/order.py` — and the kitchen alone is still a map worth
    drawing, because it is where the food currently is."""
    order, token = tracked
    order.delivery_lat = order.delivery_lng = None
    await db.commit()

    body = (await client.get(f"/api/track/order/{token}")).json()
    assert body["dest_lat"] is None
    assert body["map"] is not None
    assert body["origin_lat"] == pytest.approx(KITCHEN[0])


async def test_an_order_with_no_coordinates_anywhere_gets_no_map(
    client, db, self_delivering, tracked
):
    """No door, no kitchen, no map — and the page renders that absence rather
    than a grey rectangle that reads as a failed tile."""
    order, token = tracked
    order.delivery_lat = order.delivery_lng = None
    self_delivering.latitude = self_delivering.longitude = None
    await db.commit()

    body = (await client.get(f"/api/track/order/{token}")).json()
    assert body["map"] is None


async def test_the_frame_holds_still_while_the_rider_moves_a_little(
    client, db, self_delivering, rider, tracked
):
    """⚠️ THE WHOLE REASON THE BASEMAP STOPPED FLICKERING.

    An unquantised centre follows the rider metre by metre, so every ping is a
    different image URL — a fetch, and a visible flash, for a movement nobody
    can see. The frame must survive ordinary travel.
    """
    order, token = tracked
    run = await _on_the_road(db, self_delivering, order)

    await runs.record_ping(db, run, lat=17.4340, lng=78.3900, accuracy_m=8.0)
    first = (await client.get(f"/api/track/order/{token}?w=600&h=340")).json()

    # ~40 metres down the road, which is a reporting step for a moving rider.
    await runs.record_ping(db, run, lat=17.43436, lng=78.39012, accuracy_m=8.0)
    second = (await client.get(f"/api/track/order/{token}?w=600&h=340")).json()

    assert first["map"]["key"] == second["map"]["key"]
    assert first["rider_lat"] != second["rider_lat"]


async def test_a_frame_somewhere_else_entirely_is_refused(tracked):
    """⚠️ THE ONLY THING STOPPING AN OPEN, BILLED MAP PROXY.

    The browser names the frame so the URL stays stable between polls. Without
    this, anyone holding one tracking token could name any centre on Earth and
    spend our Static Maps quota an image at a time.
    """
    tokyo = mapframe.Frame(35.6762, 139.6503, 14, 600, 340)
    assert not mapframe.accepts(tokyo, [DOOR, KITCHEN])

    here = mapframe.frame_for([DOOR, KITCHEN], width=600, height=340)
    assert mapframe.accepts(here, [DOOR, KITCHEN])


async def test_an_absurd_zoom_or_size_is_refused(tracked):
    """Google refuses these anyway; refusing them here means a bad URL costs a
    fallback rather than a round trip and a 403 rendered as a broken image."""
    assert not mapframe.accepts(mapframe.Frame(*DOOR, 21, 600, 340), [DOOR])
    assert not mapframe.accepts(mapframe.Frame(*DOOR, 14, 2000, 340), [DOOR])


async def test_the_projection_round_trips():
    """⚠️ THE BROWSER IMPLEMENTS THIS SAME PROJECTION.

    `frontend/lib/track/mercator.ts` places the markers on the picture this
    module frames. A disagreement between the two does not fail loudly — it
    quietly puts somebody's dinner in the wrong street.
    """
    for zoom in (11, 14, 17):
        x, y = mapframe.project(*DOOR, zoom)
        lat, lng = mapframe.unproject(x, y, zoom)
        assert lat == pytest.approx(DOOR[0], abs=1e-6)
        assert lng == pytest.approx(DOOR[1], abs=1e-6)


# --------------------------------------------------------------- the stream


async def test_the_stream_sends_the_order_and_then_says_it_is_settled(
    client, db, self_delivering, rider, tracked
):
    """A delivered order is a receipt. The stream says so and stops, rather
    than holding a connection open to repeat itself at somebody's battery."""
    order, token = tracked
    run = await _on_the_road(db, self_delivering, order)
    await runs.record_ping(db, run, lat=17.4340, lng=78.3900, accuracy_m=8.0)
    await runs.deliver(db, run)

    async with client.stream("GET", f"/api/track/order/{token}/stream") as live:
        assert live.status_code == 200
        assert live.headers["content-type"].startswith("text/event-stream")
        body = ""
        async for chunk in live.aiter_text():
            body += chunk
            if "event: settled" in body:
                break

    assert "event: tracking" in body
    assert '"status": "completed"' in body or '"status":"completed"' in body
    # ⚠️ AND NOT A POSITION. The trip is over, so the stream is carrying a
    # receipt — the same gate, applied to the same fields, on the way out.
    assert '"rider_lat": null' in body or '"rider_lat":null' in body


async def test_an_unknown_token_is_told_so_rather_than_retried_forever(client):
    async with client.stream("GET", "/api/track/order/nope/stream") as live:
        body = ""
        async for chunk in live.aiter_text():
            body += chunk
            if "event: gone" in body:
                break

    assert "event: gone" in body


# ------------------------------------------------------------- the map key


async def test_no_browser_key_configured_is_a_supported_answer(client, monkeypatch):
    """Unset is not broken. The page falls back to the server-proxied static
    basemap, which needs no browser key because the credential never leaves the
    server — the behaviour every tracking link had before the interactive map
    existed."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_maps_browser_key", "")

    body = (await client.get("/api/track/map-config")).json()
    assert body["browser_key"] is None


async def test_the_browser_key_is_served_when_it_is_its_own_key(
    client, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_places_api_key", "server-side-key")
    monkeypatch.setattr(settings, "google_maps_browser_key", "browser-side-key")

    body = (await client.get("/api/track/map-config")).json()
    assert body["browser_key"] == "browser-side-key"


async def test_the_places_key_is_never_served_to_a_browser(client, monkeypatch):
    """⚠️ THE ONE MISCONFIGURATION WORTH REFUSING RATHER THAN SERVING.

    Pasting the Places key into the browser setting is the obvious mistake — it
    is the Google key already in the environment. Serving it publishes, at an
    unauthenticated URL, a credential whose only protection is an IP restriction
    a browser can never satisfy, and every Places lookup in the system becomes
    billable by anybody who opens a tracking link.

    Falling back to the static map costs a feature. Serving this costs money and
    cannot be noticed from the page.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_places_api_key", "the-one-key")
    monkeypatch.setattr(settings, "google_maps_browser_key", "the-one-key")

    body = (await client.get("/api/track/map-config")).json()
    assert body["browser_key"] is None
