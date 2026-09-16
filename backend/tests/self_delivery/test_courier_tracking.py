"""The diner's view of a rider who does not work for the restaurant.

⚠️ THE BUG THIS FILE HOLDS THE LINE ON. Everything diner-facing read the rider
from `tracking.live_run` + `position_of`, which are `DeliveryRun` and
`DeliveryPing` — the restaurant's OWN rider. A Pidge or Uber order writes a
`deliveries` row and never a run, so an aggregator delivery showed no rider on
the tracker screen, no rider on `/t/<token>` and no rider marker on the map,
under a button that says "Track your rider". The courier's name and its own
tracking link were already on that row, refreshed on every poll, read by
nothing but the merchant console.

⚠️ AND STILL NO COORDINATES, BECAUSE WE HAVE NONE. Nothing stores a courier's
position — Uber sends one that `app/api/delivery.py` deliberately drops, and
Pidge's measured API has no location endpoint — so `rider_lat`/`rider_lng` stay
null for an aggregator and the provider's own page is the live answer. A test
that asserted a courier position would be asserting a feature that does not
exist.
"""

from __future__ import annotations

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.db import get_session
from app.models.delivery import (
    CourierProvider,
    Delivery,
    DeliveryStatus,
)
from app.self_delivery import tracking

PHONE = "919812345678"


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
async def tracked(db, make_order):
    """An accepted order the diner holds a tracking link for. No own rider."""
    order = await make_order()
    token = tracking.mint_link(order)
    await db.commit()
    return order, token


async def _courier(
    db,
    order,
    *,
    status: DeliveryStatus = DeliveryStatus.assigned,
    name: str | None = "Ramesh Kumar",
    url: str | None = "https://track.pidge.in/abc123",
    provider: CourierProvider = CourierProvider.pidge,
) -> Delivery:
    row = Delivery(
        restaurant_id=order.restaurant_id,
        order_id=order.id,
        provider=provider,
        status=status,
        external_id="pidge-1",
        courier_name=name,
        courier_phone=PHONE,
        tracking_url=url,
    )
    db.add(row)
    await db.commit()
    return row


# ------------------------------------------------------------------ the page


async def test_the_courier_rider_reaches_the_page(client, db, tracked):
    """⚠️ THE WHOLE POINT. This body used to carry nulls for every rider field
    while the `deliveries` row beside it named the person at the door."""
    order, token = tracked
    await _courier(db, order)

    body = (await client.get(f"/api/track/order/{token}")).json()

    # First name only, the same courtesy the restaurant's own rider gets.
    assert body["rider_name"] == "Ramesh"
    assert body["courier_tracking_url"] == "https://track.pidge.in/abc123"
    # ⚠️ THE WORDS, NOT THE ENUM. `pidge` on a phone is a database column.
    assert body["courier_label"] == "Pidge"
    assert "_" not in body["courier_label"]


async def test_the_courier_has_no_position_and_does_not_pretend_to(
    client, db, tracked
):
    """Nothing stores a courier's coordinates, so the map still draws the door
    alone — and the page must not imply otherwise."""
    order, token = tracked
    await _courier(db, order)

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_lat"] is None
    assert body["rider_lng"] is None
    assert body["rider_km_away"] is None


async def test_the_riders_phone_number_never_leaves_the_console(
    client, db, tracked
):
    """⚠️ `deliveries.courier_phone` IS HELD AND IS NOT THE DINER'S TO HAVE.
    The self-delivery page publishes no rider's number either, and a courier's
    own page carries a masked call button."""
    order, token = tracked
    await _courier(db, order)

    raw = (await client.get(f"/api/track/order/{token}")).text

    assert PHONE not in raw
    assert "courier_phone" not in raw


async def test_a_dispatch_nobody_has_accepted_names_nobody(client, db, tracked):
    """⚠️ A BOOKING IS NOT A PERSON. `courier_name` before assignment is either
    absent or the provider's placeholder, and "X is on the way" about a job no
    rider has picked up is a lie with a name in it."""
    order, token = tracked
    await _courier(db, order, status=DeliveryStatus.pending, name=None, url=None)

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_name"] is None
    assert body["courier_tracking_url"] is None
    # No card at all rather than an empty one.
    assert body["courier_label"] is None


async def test_a_booking_with_a_link_can_be_followed_before_assignment(
    client, db, tracked
):
    """The link is worth having early — it is where the provider says what is
    happening — but it does not invent a rider to go with it."""
    order, token = tracked
    await _courier(db, order, status=DeliveryStatus.booked, name=None)

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_name"] is None
    assert body["courier_label"] == "Pidge"
    assert body["courier_tracking_url"].startswith("https://")


async def test_a_finished_delivery_shows_no_rider(client, db, tracked):
    """The rule `position_of` already applies to a run: a journey that ended
    has nobody to point at. `LIVE` is the dispatcher's own tuple."""
    order, token = tracked
    await _courier(db, order, status=DeliveryStatus.delivered)

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_name"] is None
    assert body["courier_label"] is None
    assert body["courier_tracking_url"] is None


async def test_an_order_with_no_courier_is_unchanged(client, tracked):
    order, token = tracked

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["courier_label"] is None
    assert body["courier_tracking_url"] is None
    assert body["rider_name"] is None


# ------------------------------------------------------------------ the flow


async def test_the_tracker_screen_names_the_courier_rider(db, tracked):
    """The question answered without a tap, on the screen they already have."""
    from app.chat import tracking_flow
    from app.chat.flow_crypto import Request

    order, token = tracked
    await _courier(db, order)

    opened = await tracking_flow.exchange(
        db,
        Request(
            action="INIT", screen=None, data={}, flow_token=token,
            version="3.0", aes_key=b"", iv=b"",
        ),
    )

    assert "Ramesh is on the way" in opened["data"]["status"]
    # Still the words for where the ORDER is, with the rider appended to them.
    assert opened["data"]["status"].startswith("being cooked now")


async def test_the_screen_gains_no_new_data_key(db, tracked):
    """⚠️ THE PROPERTY THAT KEPT THIS CHANGE OFF META'S PUBLISH PATH. A screen's
    `data` keys are declared in the flow JSON, this flow is PUBLISHED, and Meta
    cannot update a published flow — so a new key means a new flow object and
    every tenant repointed at it. The rider goes into `status`, which is already
    bound."""
    from app.chat import tracking_flow
    from app.chat.flow_crypto import Request

    order, token = tracked
    await _courier(db, order)

    opened = await tracking_flow.exchange(
        db,
        Request(
            action="INIT", screen=None, data={}, flow_token=token,
            version="3.0", aes_key=b"", iv=b"",
        ),
    )

    declared = set(tracking_flow._track_screen()["data"])
    assert set(opened["data"]) == declared == {
        "heading", "status", "summary", "track_url"
    }


async def test_an_unassigned_courier_adds_nothing_to_the_screen(db, tracked):
    from app.chat import tracking_flow
    from app.chat.flow_crypto import Request

    order, token = tracked
    await _courier(db, order, status=DeliveryStatus.booked, name="Ramesh Kumar")

    opened = await tracking_flow.exchange(
        db,
        Request(
            action="INIT", screen=None, data={}, flow_token=token,
            version="3.0", aes_key=b"", iv=b"",
        ),
    )

    assert "on the way" not in opened["data"]["status"]
    assert opened["data"]["status"] == "being cooked now"
