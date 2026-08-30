"""Uber's wire format, exercised rather than described.

Against `httpx.MockTransport`, not a stubbed client — the same reasoning
`tests/channels/conftest.py:209` gives. A hand-rolled mock would have accepted
the customer id in the wrong path segment, the OAuth body as JSON instead of a
form, and a fee read as rupees; a transport sees the real request.

⚠️ THE TOKEN TEST IS THE ONE THAT MATTERS. A thirty-day token fetched per call
still works — every response is correct, every order dispatches — it just
doubles the latency of every quote, invisibly and forever. It is the mistake
Uber's own documentation warns about, and nothing but a test that counts the
auth calls would ever notice it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.delivery.base import Address, Coverage, CourierError
from app.delivery.uber import AUTH_URL, TOKEN_MARGIN, UberDirect

KITCHEN = Address(
    line="Test Kitchen, Banjara Hills",
    latitude=17.4126,
    longitude=78.4392,
    name="Test Kitchen",
    phone="+919000000000",
)
DOOR = Address(
    line="Flat 402, Banjara Hills",
    latitude=17.4239,
    longitude=78.4738,
    phone="+919000000001",
)
READY = datetime.now(UTC) + timedelta(minutes=25)

CREDENTIALS = {
    "client_id": "cid",
    "client_secret": "shh",
    "customer_id": "cus_1234",
}

QUOTE = {
    "id": "dqt_abc",
    "fee": 6400,
    "pickup_duration": 660,
    "duration": 1500,
    "expires": "2026-08-30T12:00:00Z",
}

DELIVERY = {
    "id": "del_xyz",
    "status": "pending",
    "fee": 6400,
    "tracking_url": "https://uber.example/track/xyz",
    "courier": {"name": "Ravi", "phone_number": "+919000000002"},
}


def _routes(http, *, quote=None, delivery=None, token="tok_1", expires_in=2592000):
    """One handler covering auth, quotes and deliveries."""

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_URL:
            return httpx.Response(
                200, json={"access_token": token, "expires_in": expires_in}
            )
        if request.url.path.endswith("/delivery_quotes"):
            return httpx.Response(200, json=quote or QUOTE)
        return httpx.Response(200, json=delivery or DELIVERY)

    http.respond(handler)


def _auth_calls(http) -> int:
    return sum(1 for r in http.requests if str(r.url) == AUTH_URL)


# ----------------------------------------------------------------- the token


async def test_the_token_is_fetched_once_and_reused(http):
    """THE POINT OF THE WHOLE CACHE.

    Three calls, one OAuth exchange. Fetching per call would pass every other
    test in this file.
    """
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000)
    await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000)
    await uber.track("del_xyz")

    assert _auth_calls(http) == 1


async def test_a_cached_token_survives_a_new_client(http):
    """The cache is the credentials bundle, so a restart does not re-auth.

    An in-process cache is one every replica fills separately, which is the
    same distinction the circuit breaker draws.
    """
    _routes(http)
    first = UberDirect(CREDENTIALS)
    await first.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)
    assert first.credentials_changed

    second = UberDirect(first.credentials)
    await second.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert _auth_calls(http) == 1
    assert second.credentials_changed is False


async def test_a_token_about_to_expire_is_refreshed_early(http):
    """Refreshed within the margin, not at expiry — an avoidable 401 otherwise."""
    _routes(http)
    stale = dict(CREDENTIALS)
    stale["access_token"] = "old"
    stale["token_expires_at"] = (
        datetime.now(UTC) + TOKEN_MARGIN - timedelta(hours=1)
    ).isoformat()

    uber = UberDirect(stale)
    await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert _auth_calls(http) == 1
    assert uber.credentials["access_token"] == "tok_1"


async def test_the_original_credentials_dict_is_not_mutated(http):
    """It is the account row's value. Mutating it in place would make
    "did the token change?" unanswerable, and the flag is the only thing that
    triggers a write-back."""
    _routes(http)
    original = dict(CREDENTIALS)
    uber = UberDirect(original)

    await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert "access_token" not in original
    assert uber.credentials["access_token"] == "tok_1"


async def test_a_401_drops_the_cached_token_and_is_retryable(http):
    """A rotated token is recoverable by fetching another, so NOT permanent —
    marking it permanent would decline the order instead of re-authenticating."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_URL:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 99999})
        calls["n"] += 1
        return httpx.Response(401, json={"code": "unauthorized"})

    http.respond(handler)
    uber = UberDirect(CREDENTIALS)

    with pytest.raises(CourierError) as caught:
        await uber.track("del_xyz")

    assert caught.value.permanent is False
    assert "access_token" not in uber.credentials


# ------------------------------------------------------------- construction


async def test_the_request_is_built_the_way_uber_documents_it(http):
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_250)

    auth = next(r for r in http.requests if str(r.url) == AUTH_URL)
    assert b"grant_type=client_credentials" in auth.content
    assert b"scope=eats.deliveries" in auth.content

    quoted = http.last
    assert quoted.url.path == "/v1/customers/cus_1234/delivery_quotes"
    assert quoted.headers["Authorization"] == "Bearer tok_1"
    body = json.loads(quoted.content)
    # The quote is for when the food is READY, which is the whole reason
    # booking happens at acceptance rather than at hand-off.
    assert body["pickup_ready_dt"].endswith("Z")
    assert body["manifest_total_value"] == 50_250
    assert body["dropoff_latitude"] == DOOR.latitude


async def test_the_fee_is_read_as_paise_not_rupees(http):
    """Uber returns the currency's MINOR unit, which for INR is already paise.

    Dividing by 100 "to get rupees" and storing that would under-bill by two
    orders of magnitude and never raise.
    """
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.fee_paise == 6400
    assert isinstance(quote.fee_paise, int)


async def test_seconds_become_minutes(http):
    """The router thinks in minutes; Uber reports seconds. 660s is 11 minutes,
    not 660 — an eleven-hour ETA would lose every ranking."""
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.pickup_eta_minutes == 11.0
    assert quote.dropoff_eta_minutes == 25.0


async def test_booking_carries_the_order_code_and_returns_the_courier(http):
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    booking = await uber.book(quote, reference="ND123456")

    body = json.loads(http.last.content)
    assert body == {"quote_id": "dqt_abc", "external_id": "ND123456"}
    assert booking.external_id == "del_xyz"
    assert booking.courier_name == "Ravi"
    assert booking.tracking_url == "https://uber.example/track/xyz"


async def test_uber_statuses_map_onto_ours(http):
    """`dropoff` still means "carrying it", so it is `picked_up`, not a new
    state of its own — the enum is ours and does not grow a member per
    provider."""
    _routes(http, delivery={**DELIVERY, "status": "dropoff"})
    uber = UberDirect(CREDENTIALS)

    booking = await uber.track("del_xyz")

    assert booking.status == "picked_up"


# --------------------------------------------------------------- refusals


async def test_a_permanent_refusal_is_a_decline_not_a_fault(http):
    """⚠️ AN ADDRESS PROBLEM MUST NOT OPEN A CIRCUIT.

    Uber saying "I will not serve this address" is the same answer as having no
    driver free. Counting it as a failure would retire a working courier over
    one bad postcode.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_URL:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 99999})
        return httpx.Response(400, json={"code": "address_undeliverable"})

    http.respond(handler)
    uber = UberDirect(CREDENTIALS)

    assert (
        await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)
    ) is None


async def test_a_500_is_raised_so_the_breaker_can_see_it(http):
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_URL:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 99999})
        return httpx.Response(503, text="upstream")

    http.respond(handler)
    uber = UberDirect(CREDENTIALS)

    with pytest.raises(CourierError) as caught:
        await uber.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert caught.value.permanent is False


async def test_a_transport_failure_is_never_permanent(http):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    http.respond(handler)
    uber = UberDirect(CREDENTIALS)

    with pytest.raises(CourierError) as caught:
        await uber.track("del_xyz")

    # Nothing refused the request, so nothing was decided about it.
    assert caught.value.permanent is False


async def test_unconfigured_credentials_never_reach_the_network(http):
    uber = UberDirect({"client_id": "cid"})

    assert uber.configured is False
    with pytest.raises(CourierError):
        await uber.track("del_xyz")
    assert http.requests == []


# --------------------------------------------------------------- coverage


def test_coverage_is_local_and_three_valued():
    uber = UberDirect(
        CREDENTIALS, {"latitude": 17.4126, "longitude": 78.4392, "radius_km": 15}
    )

    assert uber.covers(KITCHEN, DOOR) is Coverage.yes
    assert uber.covers(KITCHEN, Address(line="Bhongir", latitude=17.51, longitude=78.88)) is Coverage.no
    # No coordinates is not "we do not serve you" — it is "nobody can quote
    # this", and only the first is fixable by geocoding.
    assert uber.covers(KITCHEN, Address(line="behind the temple")) is Coverage.unquotable


def test_an_unconfigured_region_asks_rather_than_assuming():
    """Uber is the authority on its own coverage and refuses what it cannot
    serve. One wasted call beats silently never dispatching."""
    assert UberDirect(CREDENTIALS).covers(KITCHEN, DOOR) is Coverage.yes
