"""Pidge's push callback, and the fact that nobody has ever seen one.

⚠️ THIS PROVIDER'S CALLBACKS WERE DROPPED IN SILENCE. `_read` handled shadowfax
and uber_direct and returned `None, None, None` for everything else with no log
line at all, so every Pidge update waited for the next poll tick and no evidence
of the callback existed anywhere. That is the failure the credential refusal had
— "two greps across the API logs, 30 minutes and 2 hours, both empty".

⚠️ AND THE CONTRACT IS STILL UNMEASURED, WHICH IS WHY THE PARSER READS THE ORDER
OBJECT RATHER THAN AN ENVELOPE. `pidge.py`'s header is a list of what guessing
that provider cost, so the one Pidge shape that WAS measured — what
`GET /order/{id}` returns, which `_booking` already parses — is the only thing
assumed here, in the two ways a push could carry it: wrapped in `data`, or bare.
Anything else is refused and its SHAPE logged, so the first real callback tells
us what to fix instead of vanishing.
"""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import delivery as delivery_api
from app.core.config import settings
from app.core.db import get_session
from app.models.delivery import CourierProvider, Delivery, DeliveryStatus

TOKEN = "callback-tok"
RIDER_PHONE = "919812345678"
DOOR = "Flat 402, Banjara Hills"


def order_object(
    *,
    pidge_id: str = "PDG-1",
    status: str = "rider_assigned",
    rider: dict | None = None,
    **extra,
) -> dict:
    """What `GET /order/{id}` returns, which is the measured shape."""
    trip = {
        "id": "trip-1",
        "status": status,
        "tracking_url": "https://track.pidge.in/abc123",
        "rider": rider if rider is not None else {
            "name": "Ramesh Kumar", "mobile": RIDER_PHONE,
        },
    }
    return {"data": {"id": pidge_id, "trips": [trip], **extra}}


@pytest.fixture
def sessioned(monkeypatch, sessions):
    monkeypatch.setattr(delivery_api, "SessionLocal", sessions)


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setattr(settings, "delivery_callback_token", TOKEN)
    api = FastAPI()
    api.include_router(delivery_api.router)
    # The route resolves per-account tokens against `courier_accounts`.
    api.dependency_overrides[get_session] = lambda: db
    return AsyncClient(transport=ASGITransport(app=api), base_url="http://test")


@pytest.fixture
def captured(monkeypatch):
    """Keep the route's background task off a real database."""
    calls: list[tuple[CourierProvider, dict]] = []

    async def _fake(provider, payload, restaurant_id=None):
        calls.append((provider, payload, restaurant_id))

    monkeypatch.setattr(delivery_api, "handle_callback", _fake)
    return calls


async def _booked(
    delivery, order, restaurant, *, status=DeliveryStatus.booked, **kwargs
):
    return await delivery(
        await order(restaurant),
        status=status,
        provider=CourierProvider.pidge,
        external_id="PDG-1",
        **kwargs,
    )


# --------------------------------------------------------------- the route


async def test_the_route_accepts_pidge_at_all(client, captured):
    """`pidge` is a `CourierProvider`, so the URL always authenticated — it was
    the parser behind it that threw the payload away."""
    async with client as http:
        answer = await http.post(
            f"/api/webhooks/delivery/pidge/{TOKEN}", json=order_object()
        )

    assert answer.status_code == 200
    assert answer.text == "EVENT_RECEIVED"
    assert captured and captured[0][0] is CourierProvider.pidge


# -------------------------------------------------------------- the parser


async def test_a_wrapped_callback_advances_the_delivery(
    db, sessioned, restaurant, order, delivery
):
    row = await _booked(delivery, order, restaurant)

    await delivery_api.handle_callback(CourierProvider.pidge, order_object())

    await db.refresh(row)
    assert row.status is DeliveryStatus.assigned
    assert row.courier_name == "Ramesh Kumar"
    assert row.courier_phone == RIDER_PHONE
    assert row.tracking_url == "https://track.pidge.in/abc123"


async def test_a_bare_callback_is_read_the_same_way(
    db, sessioned, restaurant, order, delivery
):
    """⚠️ NOBODY KNOWS WHICH OF THESE PIDGE SENDS. Accepting both is cheap;
    guessing one and being wrong is a provider that appears to work and never
    updates anything."""
    row = await _booked(delivery, order, restaurant)

    await delivery_api.handle_callback(
        CourierProvider.pidge, order_object()["data"]
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.assigned
    assert row.courier_name == "Ramesh Kumar"


async def test_a_pickup_event_moves_it_to_picked_up(
    db, sessioned, restaurant, order, delivery
):
    row = await _booked(delivery, order, restaurant, status=DeliveryStatus.assigned)

    await delivery_api.handle_callback(
        CourierProvider.pidge, order_object(status="out_for_delivery")
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.picked_up


async def test_a_redelivered_callback_changes_nothing_twice(
    db, sessioned, restaurant, order, delivery
):
    """Acking first makes retries the normal case, not an edge one."""
    row = await _booked(delivery, order, restaurant)

    for _ in range(3):
        await delivery_api.handle_callback(
            CourierProvider.pidge, order_object(status="delivered")
        )

    await db.refresh(row)
    assert row.status is DeliveryStatus.delivered


async def test_a_late_callback_cannot_walk_it_backwards(
    db, sessioned, restaurant, order, delivery
):
    row = await _booked(delivery, order, restaurant, status=DeliveryStatus.delivered)

    await delivery_api.handle_callback(
        CourierProvider.pidge, order_object(status="rider_assigned")
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.delivered


async def test_a_callback_without_a_price_does_not_blank_the_booked_fee(
    db, sessioned, restaurant, order, delivery
):
    """⚠️ A PUSH IS NOT A PRICE. `_refresh` skips a falsy fee, and `fallback_fee`
    is 0 here precisely so an omitted one cannot overwrite what booking
    charged."""
    row = await _booked(delivery, order, restaurant, booked_fee_paise=9400)

    await delivery_api.handle_callback(CourierProvider.pidge, order_object())

    await db.refresh(row)
    assert row.booked_fee_paise == 9400


# ------------------------------------------------------- what it refuses


async def test_our_own_reference_is_not_a_key_to_match_on(
    db, sessioned, restaurant, order, delivery, caplog
):
    """⚠️ THE TRAP `_read_shadowfax` DOCUMENTS ABOUT `order_id`. `source_order_id`
    is the reference WE sent; `deliveries.external_id` holds PIDGE's id. Matching
    on ours would resolve the wrong column while looking like it worked."""
    row = await _booked(delivery, order, restaurant)

    with caplog.at_level(logging.INFO, logger="nokvo.api.delivery"):
        await delivery_api.handle_callback(
            CourierProvider.pidge,
            {"data": {"source_order_id": "PDG-1", "status": "delivered"}},
        )

    await db.refresh(row)
    assert row.status is DeliveryStatus.booked
    assert "not understood" in caplog.text


async def test_an_unmapped_event_is_ignored_rather_than_read_as_booked(
    db, sessioned, restaurant, order, delivery, caplog
):
    """⚠️ `_booking` DEFAULTS AN UNKNOWN STATUS TO `booked`, which is right for a
    poll and wrong for a push: an event we do not recognise is not a status
    change. Mapped explicitly here for that reason."""
    row = await _booked(delivery, order, restaurant, status=DeliveryStatus.assigned)

    with caplog.at_level(logging.INFO, logger="nokvo.api.delivery"):
        await delivery_api.handle_callback(
            CourierProvider.pidge, order_object(status="hub_scan_complete")
        )

    await db.refresh(row)
    assert row.status is DeliveryStatus.assigned
    assert "hub_scan_complete" in caplog.text


async def test_an_unreadable_payload_names_its_shape_and_not_its_contents(
    db, sessioned, restaurant, order, delivery, caplog
):
    """⚠️ THE WHOLE POINT OF THIS BRANCH. The contract is unmeasured, so the
    first callback we cannot read has to say what arrived — and a payload
    carries a diner's address and a rider's mobile, so it says the KEYS."""
    await _booked(delivery, order, restaurant)

    with caplog.at_level(logging.INFO, logger="nokvo.api.delivery"):
        await delivery_api.handle_callback(
            CourierProvider.pidge,
            {
                "event_name": "trip.updated",
                "payload": {
                    "reference": "PDG-1",
                    "state": "DELIVERED",
                    "drop": {"address": DOOR, "phone": RIDER_PHONE},
                },
            },
        )

    assert "not understood" in caplog.text
    # The names that identify the contract…
    assert "event_name" in caplog.text
    assert "state" in caplog.text
    assert "address" in caplog.text
    # …and none of the values behind them.
    assert DOOR not in caplog.text
    assert RIDER_PHONE not in caplog.text


async def test_a_callback_for_a_delivery_we_never_booked_is_dropped(
    db, sessioned, restaurant, order, delivery
):
    row = await _booked(delivery, order, restaurant)

    await delivery_api.handle_callback(
        CourierProvider.pidge, order_object(pidge_id="somebody-elses")
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.booked


def test_the_shape_helper_keeps_keys_and_drops_values():
    shape = delivery_api._shape(
        {"a": {"b": [{"c": "secret", "d": 1}]}, "e": True}
    )

    assert shape == {"a": {"b": [{"c": "str", "d": "int"}, "…"]}, "e": "bool"}
