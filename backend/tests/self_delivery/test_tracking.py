"""The diner's view: where the food is, where the rider is, and what they thought.

⚠️ THE PRIVACY RULE THAT MATTERS MOST IN THIS FILE. A rider's position is a
named worker's location shown to a customer, and the boundary they agreed to is
the trip — from the moment they tap Start to the moment they tap Delivered.
`tracking.position_of` gates on `started`, not on "a ping exists", so an order
looked at afterwards shows an old order and never a person. Three tests below
exist only to hold that line.

⚠️ THE TOKEN DOES NOT EXPIRE, WHICH IS THE ONE PLACE IT DIFFERS FROM A RIDER'S.
A rider's link is a key to change something; this one is a receipt, and a diner
opening it next week to leave feedback they did not get to at the door is the
thing working rather than a hole in it.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.db import get_session
from app.models.order import OrderStatus
from app.models.self_delivery import DeliveryRun
from app.orders.service import OrderService
from app.self_delivery import runs, tracking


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
async def tracked(db, self_delivering, rider, make_order):
    """An accepted order with a tracking link the diner holds."""
    order = await make_order()
    token = tracking.mint_link(order)
    await db.commit()
    return order, token


async def _put_a_rider_on_the_road(db, restaurant, order):
    await OrderService(db).set_status(restaurant.id, order.code, OrderStatus.ready)
    run = (
        await db.execute(select(DeliveryRun).where(DeliveryRun.order_id == order.id))
    ).scalars().one()
    rider_token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, rider_token))
    return run


# ------------------------------------------------------------------- reading


async def test_the_diner_is_told_where_the_order_is_in_words(client, tracked):
    order, token = tracked

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["code"] == order.code
    assert body["status"] == "preparing"
    # ⚠️ THE WORDS, NOT THE ENUM. "out_for_delivery" reaching a phone is wire
    # format, not English — `STATUS_LABELS` exists for exactly this.
    assert body["status_label"] == "being cooked now"
    assert "_" not in body["status_label"]


async def test_an_unknown_token_is_404(client):
    assert (await client.get("/api/track/order/nope")).status_code == 404


async def test_no_rider_position_before_the_trip_starts(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_lat"] is None
    assert body["rider_name"] is None


async def test_the_rider_appears_once_they_are_on_the_road(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.record_ping(db, run, lat=17.40, lng=78.44, accuracy_m=10.0)

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_lat"] == pytest.approx(17.40)
    # First name only: the diner needs somebody to greet at the door, not a
    # personnel record.
    assert body["rider_name"] == "Ravi"
    assert body["rider_km_away"] is not None


async def test_the_position_disappears_the_moment_the_trip_ends(
    client, db, self_delivering, rider, tracked
):
    """⚠️ THE LINE THIS WHOLE FILE EXISTS TO HOLD.

    Serving the last known position after delivery keeps showing where somebody
    was long after they stopped delivering — most likely their next stop, or
    home. The gate is the run being live, not a ping existing.
    """
    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.record_ping(db, run, lat=17.40, lng=78.44, accuracy_m=10.0)

    await runs.deliver(db, run)

    body = (await client.get(f"/api/track/order/{token}")).json()
    assert body["status"] == "completed"
    assert body["rider_lat"] is None
    assert body["rider_lng"] is None
    assert body["rider_name"] is None


async def test_a_cancelled_run_shows_no_position_either(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.record_ping(db, run, lat=17.40, lng=78.44, accuracy_m=10.0)
    run.status = run.status.__class__.cancelled
    await db.commit()

    body = (await client.get(f"/api/track/order/{token}")).json()

    assert body["rider_lat"] is None


# ------------------------------------------------------------------ feedback


async def test_feedback_is_closed_until_the_food_arrives(client, tracked):
    """A rating collected mid-cook is a rating of the wait, and the restaurant
    cannot tell the difference afterwards."""
    _, token = tracked

    assert (await client.get(f"/api/track/order/{token}")).json()["can_review"] is False
    response = await client.post(
        f"/api/track/order/{token}/feedback", json={"rating": 5}
    )
    assert response.status_code == 409


async def test_feedback_is_recorded_once_the_order_is_complete(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.deliver(db, run)

    body = (
        await client.post(
            f"/api/track/order/{token}/feedback",
            json={"rating": 5, "comment": "  Hot and on time.  "},
        )
    ).json()

    assert body["my_rating"] == 5
    assert body["my_comment"] == "Hot and on time."


async def test_a_second_submission_corrects_the_first(
    client, db, self_delivering, rider, tracked
):
    """⚠️ NOT A 409, AND NOT A SECOND ROW. The Flow can be reopened from
    WhatsApp for as long as the message exists, so changing your mind is
    ordinary — and `uq` on `order_id` makes two rows impossible anyway."""
    from app.models.self_delivery import OrderFeedback

    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.deliver(db, run)

    await client.post(f"/api/track/order/{token}/feedback", json={"rating": 2})
    body = (
        await client.post(
            f"/api/track/order/{token}/feedback",
            json={"rating": 4, "comment": "Better than I first said."},
        )
    ).json()

    assert body["my_rating"] == 4
    rows = (
        await db.execute(
            select(OrderFeedback).where(OrderFeedback.order_id == order.id)
        )
    ).scalars().all()
    assert len(rows) == 1


async def test_a_rating_outside_one_to_five_is_refused(
    client, db, self_delivering, rider, tracked
):
    order, token = tracked
    run = await _put_a_rider_on_the_road(db, self_delivering, order)
    await runs.deliver(db, run)

    assert (
        await client.post(f"/api/track/order/{token}/feedback", json={"rating": 6})
    ).status_code == 422
    assert (
        await client.post(f"/api/track/order/{token}/feedback", json={"rating": 0})
    ).status_code == 422


# ---------------------------------------------------------------------- token


async def test_the_plaintext_tracking_token_is_never_stored(db, tracked):
    from app.self_delivery import tokens

    order, token = tracked

    assert order.tracking_token_hash == tokens.fingerprint(token)
    assert token not in (order.tracking_token_hash or "")


async def test_minting_again_replaces_the_old_link(db, tracked):
    """An order with two live tracking links is two things to revoke."""
    order, first = tracked

    second = tracking.mint_link(order)
    await db.commit()

    assert (await tracking.resolve(db, second)).id == order.id
    with pytest.raises(tracking.TrackingNotFound):
        await tracking.resolve(db, first)


async def test_an_order_with_no_link_cannot_be_reached_by_an_empty_token(db):
    """A bare `/t/` must not resolve to whichever order has a null hash — and
    every order placed before this feature existed has one."""
    with pytest.raises(tracking.TrackingNotFound):
        await tracking.resolve(db, "")
