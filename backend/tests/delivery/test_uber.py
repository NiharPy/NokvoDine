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
from dataclasses import replace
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

# ⚠️ CAPTURED FROM A LIVE QUOTE, NOT INVENTED. The first version of this
# fixture was written from an assumption about the wire format and encoded a
# bug: it used `pickup_duration: 660` "seconds", and the client divided by 60.
# Uber's durations are MINUTES, which only a real response proved —
# `created` + `duration` lands exactly on `dropoff_eta`.
#
# Banjara Hills -> Hitec City, 2026-08-30.
QUOTE = {
    "kind": "delivery_quote",
    "id": "dqt_abc",
    "created": "2026-08-30T07:33:29.983Z",
    "expires": "2026-08-30T07:48:29.983Z",
    "fee": 19731,
    "currency": "inr",
    "currency_type": "INR",
    "dropoff_eta": "2026-08-30T09:07:44Z",
    "duration": 94,
    "pickup_duration": 25,
    "dropoff_deadline": "2026-08-30T09:19:35Z",
    "warnings": None,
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
        if request.url.path.endswith("/deliveries"):
            # ⚠️ THE MOCK ENFORCES UBER'S CONTRACT. It used to return 200 for
            # any body, which is precisely why a `book()` missing seven
            # required fields passed its own test. Copied from the live 400.
            body = json.loads(request.content or b"{}")
            missing = {
                field: "This field is required."
                for field in (
                    "pickup_address", "pickup_name", "pickup_phone_number",
                    "dropoff_address", "dropoff_name", "dropoff_phone_number",
                )
                if not body.get(field)
            }
            if not body.get("manifest_items"):
                missing["manifest"] = (
                    "Please provide at least one manifest item description"
                )
            if missing:
                return httpx.Response(
                    400,
                    json={"code": "invalid_params", "metadata": missing},
                )
            # Uber geocodes the strings again on create and refuses the
            # delivery when the result drifts from the quote. Measured, and
            # reproduced here so `book()` cannot quietly stop sending them.
            if body.get("quote_id") and "dropoff_latitude" not in body:
                return httpx.Response(
                    400,
                    json={
                        "code": "invalid_params",
                        "metadata": {"param_details": "delivery location changed"},
                    },
                )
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

    `"currency": "inr"` with `"fee": 19731` is ₹197.31. Dividing by 100 "to get
    rupees" and storing that would under-bill by two orders of magnitude and
    never raise.
    """
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.fee_paise == 19731
    assert isinstance(quote.fee_paise, int)


async def test_durations_are_minutes_already(http):
    """⚠️ THE BUG THIS FILE'S FIRST VERSION SHIPPED.

    The client divided by 60, on an assumption about the wire format that no
    real response was ever checked against. The captured payload settles it:
    `created` 07:33:29 plus `duration` 94 is `dropoff_eta` 09:07:44 — minutes,
    to the second.

    Sixty times too small is invisible: `router.py` scores
    `eta_minutes × lateness_paise_per_minute`, so 25 minutes to the kitchen
    contributed ₹1 instead of ₹75 and driver proximity — one of the four
    signals this router exists to weigh — quietly stopped counting.
    """
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.pickup_eta_minutes == 25.0
    assert quote.dropoff_eta_minutes == 94.0


def test_the_captured_payload_proves_the_unit():
    """The arithmetic, asserted rather than described.

    Here so that a future edit to `_minutes` cannot be justified by the
    docstring alone — this recomputes the claim from the fixture itself.
    """
    created = datetime.fromisoformat(QUOTE["created"].replace("Z", "+00:00"))
    dropoff = datetime.fromisoformat(QUOTE["dropoff_eta"].replace("Z", "+00:00"))

    gap_minutes = (dropoff - created).total_seconds() / 60
    assert abs(gap_minutes - QUOTE["duration"]) < 1.0


async def test_booking_repeats_everything_uber_demands(http):
    """⚠️ A `quote_id` ON ITS OWN IS REFUSED, and this shipped that way.

    `book()` sent `{"quote_id", "external_id"}` and would have failed on every
    order in production. Uber's own error names all seven missing fields. The
    test that covered this asserted the two-key body was correct, because the
    mock returned 200 for anything — so `_routes` below now REJECTS an
    incomplete create the way Uber does, and this can never silently regress.
    """
    _routes(http)
    uber = UberDirect(CREDENTIALS)

    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    booking = await uber.book(
        quote, reference="ND123456", items=["2 × Chicken Biryani", "Raita"]
    )

    body = json.loads(http.last.content)
    assert body["quote_id"] == "dqt_abc"
    assert body["external_id"] == "ND123456"
    assert body["pickup_address"] == KITCHEN.line
    assert body["pickup_name"] == "Test Kitchen"
    assert body["dropoff_address"] == DOOR.line
    # A bare WhatsApp id is `919…` with no plus; Uber wants E.164, converted at
    # this boundary rather than by changing what a wa_id means everywhere else.
    assert body["dropoff_phone_number"] == "+919000000001"
    assert [i["name"] for i in body["manifest_items"]] == [
        "2 × Chicken Biryani",
        "Raita",
    ]
    # ⚠️ The coordinates the quote used, sent again. Without them Uber
    # geocodes the strings afresh and refuses: "delivery location changed".
    assert body["pickup_latitude"] == KITCHEN.latitude
    assert body["dropoff_longitude"] == DOOR.longitude
    # Not a test account, so no robo courier is requested.
    assert "test_specifications" not in body

    assert booking.external_id == "del_xyz"
    assert booking.courier_name == "Ravi"
    assert booking.tracking_url == "https://uber.example/track/xyz"


async def test_an_empty_manifest_is_never_sent(http):
    """Uber refuses one outright: "Please provide at least one manifest item
    description". A placeholder beats a 400 that cancels somebody's dinner."""
    _routes(http)
    uber = UberDirect(CREDENTIALS)
    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    await uber.book(quote, reference="ND123456", items=[])

    assert json.loads(http.last.content)["manifest_items"] == [
        {"name": "Food order", "quantity": 1}
    ]


async def test_a_test_account_asks_for_a_robo_courier(http):
    """Per ACCOUNT, not per deployment, so the row is self-describing: nobody
    should have to work out later whether a restaurant's deliveries were real."""
    _routes(http)
    uber = UberDirect({**CREDENTIALS, "test_mode": True})
    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    await uber.book(quote, reference="ND123456", items=["Biryani"])

    assert json.loads(http.last.content)["test_specifications"] == {
        "robo_courier_specification": {"mode": "auto"}
    }


async def test_a_quote_without_addresses_cannot_be_booked(http):
    """Belt and braces for the bug above: if a provider ever produces a quote
    that forgot what it was for, booking must refuse loudly rather than send a
    body Uber will reject."""
    _routes(http)
    uber = UberDirect(CREDENTIALS)
    quote = await uber.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    stripped = replace(quote, pickup=None, dropoff=None)

    with pytest.raises(CourierError):
        await uber.book(stripped, reference="ND123456")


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
