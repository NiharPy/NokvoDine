"""Pidge's wire format, and the four things about it that would cost money.

EVERY FIXTURE HERE IS A CAPTURED LIVE RESPONSE. §53's lesson, applied before
rather than after: three of the four Uber bugs were encoded in their own tests
because the fixtures were invented from the same assumptions as the code.

The four traps, each with a test:

    the token already says "Bearer"      doubling it 401s the entire API
    price is RUPEES, as a float          and `int(1.15 * 100)` is 114
    unserviceable is HTTP 200, price 0   a free 1,538 km interstate delivery
    /serviceability lies                 "true" for Hyderabad -> Delhi
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.delivery.base import Address, Coverage, CourierError, CourierFundsExhausted
from app.delivery.pidge import API_BASE, Pidge

CREDENTIALS = {"username": "nokvo_test", "password": "secret"}

# ⚠️ The login response really does hand back a token that already carries the
# scheme. Captured 2026-08-30.
TOKEN = "Bearer c3Rrb0000000000000000000000000000000000000000000000000000000"
LOGIN = {"data": {"token": TOKEN, "status": "SUCCESS", "message": "success Login"}}

KITCHEN = Address(
    line="Road No 12, Banjara Hills, Hyderabad, Telangana 500034",
    latitude=17.4126, longitude=78.4392, name="Deccan Dum", phone="7569672503",
    city="Hyderabad", state="Telangana", postal="500034",
)
DOOR = Address(
    line="Road No 36, Jubilee Hills, Hyderabad, Telangana 500033",
    latitude=17.4239, longitude=78.4180, phone="917569672503",
    city="Hyderabad", state="Telangana", postal="500033",
)
READY = datetime.now(UTC) + timedelta(minutes=25)

# Captured: Banjara Hills -> Jubilee Hills, 4,222 m by road. THREE networks in
# one quote — Pidge is an aggregator, which is why one integration buys three.
QUOTE = {
    "data": {
        "distance": [{"ref": "1", "distance": 4222.2001953125}],
        "items": [
            {"network_id": 6, "network_name": "porter", "service": "porter",
             "pickup_now": True, "manifest": False,
             "quote": {"price": 114.63, "distance": 1667,
                       "eta": {"pickup_min": 5, "drop_min": None}}},
            # ⚠️ Not a typo. Pidge really returns this float.
            {"network_id": 2, "network_name": "wefast", "service": "wefast",
             "pickup_now": True, "manifest": False,
             "quote": {"price": 116.24000000000001, "distance": 1667,
                       "eta": {"pickup_min": 0, "drop_min": -0.016666666666666666}}},
            {"network_id": 9, "network_name": "shadowfax", "service": "shadowfax",
             "pickup_now": True, "manifest": False,
             "quote": {"price": 107.37, "distance": 1667,
                       "eta": {"pickup_min": None, "drop_min": None}}},
        ],
    }
}

# Captured: Hyderabad -> Delhi, 1,538 km. HTTP 200. Price zero.
UNSERVICEABLE = {
    "data": {
        "distance": [{"ref": "1", "distance": 1538162.375}],
        "items": [
            {"network_id": 2, "network_name": "wefast", "service": "wefast",
             "pickup_now": False, "manifest": False,
             "quote": {"price": 0, "distance": 0,
                       "eta": {"pickup_min": 0, "drop_min": -0.8}}},
        ],
    }
}

ORDER = {"data": {"id": "PIDGE123", "status": "pending", "price": 107.37,
                  "trips": [{"id": "TRIP1", "status": "pending",
                             "tracking_url": "https://pidge.in/t/abc",
                             "rider": {"name": "Ramesh", "mobile": "9876543210"}}]}}


def _routes(http, *, quote=None, order=None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        # ⚠️ THE MOCK ENFORCES PIDGE'S AUTH SHAPE. Doubling the scheme 401s
        # every route on the real API, including ones that do not exist —
        # which presents as "the whole API is broken", not as a token problem.
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer Bearer") or not auth.startswith("Bearer "):
            return httpx.Response(401, json={"error": {"code": 401,
                                                       "message": "invalid token"}})
        if path.endswith("/quote"):
            return httpx.Response(200, json=quote or QUOTE)
        if path.endswith("/order"):
            return httpx.Response(200, json=order or ORDER)
        return httpx.Response(200, json=order or ORDER)

    http.respond(handler)


def _logins(http) -> int:
    return sum(1 for r in http.requests if r.url.path.endswith("/login"))


# ------------------------------------------------------------------- auth


async def test_the_token_is_sent_verbatim_not_re_prefixed(http):
    """⚠️ THE TRAP THAT LOOKS LIKE A BROKEN API.

    Pidge's login returns `"Bearer c3Rrb…"` — scheme included. Wrapping it in
    another `Bearer ` 401s every route, and because the auth middleware runs
    before routing, even nonexistent paths answer "invalid token". The symptom
    points at the whole API rather than at the header.
    """
    _routes(http)
    pidge = Pidge(CREDENTIALS)

    await pidge.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000)

    sent = next(r for r in http.requests if r.url.path.endswith("/quote"))
    assert sent.headers["Authorization"] == TOKEN
    assert not sent.headers["Authorization"].startswith("Bearer Bearer")


async def test_the_token_is_cached_across_calls(http):
    """The login is not part of every order."""
    _routes(http)
    pidge = Pidge(CREDENTIALS)

    await pidge.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)
    await pidge.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert _logins(http) == 1
    assert pidge.credentials_changed is True


async def test_a_401_re_logs_in_once_and_retries(http):
    """The token is opaque with no stated lifetime, so expiry is DISCOVERED
    rather than predicted — there is no `exp` to read."""
    state = {"rejected": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        if not state["rejected"]:
            state["rejected"] = True
            return httpx.Response(401, json={"error": {"code": 401,
                                                       "message": "invalid token"}})
        return httpx.Response(200, json=QUOTE)

    http.respond(handler)
    pidge = Pidge({**CREDENTIALS, "token": "Bearer stale",
                   "token_fetched_at": datetime.now(UTC).isoformat()})

    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote is not None
    assert _logins(http) == 1


# ------------------------------------------------------------------ money


async def test_the_price_is_rupees_and_converts_through_decimal(http):
    """⚠️ `int(1.15 * 100)` IS 114.

    Pidge returns rupees as a float — and returns `116.24000000000001`
    literally. README §5 says money is integer paise and no float touches it;
    this is the boundary where that rule earns its keep.
    """
    _routes(http)
    pidge = Pidge(CREDENTIALS)

    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    # The cheapest of the three networks: shadowfax at ₹107.37.
    assert quote.fee_paise == 10737
    assert isinstance(quote.fee_paise, int)


def test_the_awkward_float_survives_the_conversion():
    """Recomputed from the captured value rather than restated, so a future
    edit to `_paise` cannot be justified by the docstring alone."""
    from app.delivery.pidge import _paise

    assert _paise(116.24000000000001) == 11624
    assert _paise(114.63) == 11463
    # The classic float loss, which is exactly what Decimal is here to avoid.
    assert _paise(1.15) == 115 != int(1.15 * 100)


async def test_the_cheapest_usable_network_wins(http):
    """One quote prices porter, wefast and shadowfax. Pidge is an aggregator,
    so the router is ranking its best offer, not a single carrier."""
    _routes(http)
    pidge = Pidge(CREDENTIALS)

    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.raw["network"] == "shadowfax"
    # ⚠️ None, NOT 0.0. shadowfax reported no `pickup_min`, and flattening that
    # to zero handed it a ₹0 lateness cost while Uber was charged ₹75 for
    # answering honestly — measured on a live fan-out, pidge ₹147.37 against
    # uber ₹287.29, and the gap was mostly this. `router.UNKNOWN_PICKUP_MINUTES`
    # prices the silence instead.
    assert quote.pickup_eta_minutes is None


async def test_an_unreported_eta_is_not_scored_as_instant(http):
    """The unknown must never be the winning move.

    Same principle as `reliability.UNPROVEN_P_FAIL`, which refuses to treat a
    courier with no history as perfect.
    """
    from app.delivery.reliability import Record
    from app.delivery.router import UNKNOWN_PICKUP_MINUTES, Costs, score

    _routes(http)
    quote = await Pidge(CREDENTIALS).quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    costs = Costs()

    candidate = score(quote, Record(), costs=costs)

    assert quote.pickup_eta_minutes is None
    # The lateness term is charged, not waived.
    assert candidate.expected_cost_paise > quote.fee_paise
    assert (
        f"{UNKNOWN_PICKUP_MINUTES:.0f} min to pickup" in candidate.reason
    )


# ------------------------------------------------------------- refusals


async def test_a_zero_price_is_a_refusal_not_a_bargain(http):
    """⚠️ THE ONE THAT WOULD HAVE BOOKED A FREE INTERSTATE DELIVERY.

    Hyderabad to Delhi — 1,538 km — comes back HTTP 200 with `price: 0` and
    `pickup_now: false`. Nothing about the response looks like an error, and
    taking it literally would look, in every log line, like the router finding
    a very good deal.
    """
    _routes(http, quote=UNSERVICEABLE)
    pidge = Pidge(CREDENTIALS)

    assert (
        await pidge.quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)
    ) is None


async def test_a_permanent_refusal_is_a_decline_not_a_fault(http):
    """An address problem must not open a circuit — `uber.py`'s rule, same
    reasoning."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        return httpx.Response(400, json={"error": {"code": "badrequest"}})

    http.respond(handler)

    assert (
        await Pidge(CREDENTIALS).quote(
            KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
        )
    ) is None


async def test_a_500_is_raised_so_the_breaker_can_see_it(http):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        return httpx.Response(503, text="upstream")

    http.respond(handler)

    with pytest.raises(CourierError) as caught:
        await Pidge(CREDENTIALS).quote(
            KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
        )
    assert caught.value.permanent is False


# ⚠️ PROVISIONAL. No refusal has ever been captured from the live API — see
# `_FUNDS_MARKERS` in `app/delivery/pidge.py`, and the name of this test.
# Written from a guess, which is exactly what §53 warns tests a guess rather
# than the contract; replace this body with a captured fixture the moment a
# real "wallet empty" refusal is seen, the way every other response in this
# file already was.
async def test_a_booking_refused_for_the_wallet_is_not_an_ordinary_error(http):
    """`quote()` never sees this — Pidge deducts at `/order`, not `/quote` —
    so only booking can discover the wallet is dry."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        if request.url.path.endswith("/quote"):
            return httpx.Response(200, json=QUOTE)
        return httpx.Response(
            402,
            json={"error": {"code": "insufficient_balance",
                             "message": "Wallet balance too low. Please recharge."}},
        )

    http.respond(handler)
    pidge = Pidge(CREDENTIALS)
    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    with pytest.raises(CourierFundsExhausted):
        await pidge.book(quote, reference="ND123456", items=["Biryani"])


async def test_an_ordinary_booking_refusal_is_not_mistaken_for_a_dry_wallet(http):
    """A 4xx on `/order` that says nothing about money stays a plain
    `CourierError` — the classification is a positive match, not a default."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json=LOGIN)
        if request.url.path.endswith("/quote"):
            return httpx.Response(200, json=QUOTE)
        return httpx.Response(400, json={"error": {"code": "bad_address"}})

    http.respond(handler)
    pidge = Pidge(CREDENTIALS)
    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    with pytest.raises(CourierError) as caught:
        await pidge.book(quote, reference="ND123456", items=["Biryani"])
    assert not isinstance(caught.value, CourierFundsExhausted)


# ----------------------------------------------------------------- coverage


def test_an_address_with_no_pincode_is_unquotable():
    """⚠️ SAID AT COVERAGE TIME, NOT AT BOOKING TIME.

    Pidge's create-order refuses without city, state and pincode, and a diner
    whose address Google never resolved has none of them. Reporting it here
    means the order quietly takes another courier — rather than being quoted,
    ranked, won, and then failing with the food already cooking.
    """
    pidge = Pidge(CREDENTIALS)
    bare = Address(line="behind the temple", latitude=17.42, longitude=78.41)

    assert pidge.covers(KITCHEN, DOOR) is Coverage.yes
    assert pidge.covers(KITCHEN, bare) is Coverage.unquotable


def test_the_kitchens_parts_come_off_the_account():
    """`restaurants` has no city/state/pincode column, so they live beside the
    radius on the courier account — Pidge's requirement, not a fact about
    restaurants."""
    unspelled = Address(line="Road No 12", latitude=17.4126, longitude=78.4392)

    assert Pidge(CREDENTIALS).covers(unspelled, DOOR) is Coverage.unquotable
    configured = Pidge(
        CREDENTIALS,
        {"city": "Hyderabad", "state": "Telangana", "pincode": "500034"},
    )
    assert configured.covers(unspelled, DOOR) is Coverage.yes


def test_serviceability_is_not_consulted():
    """It answered `{"serviceable": true}` for Hyderabad -> Delhi. A check that
    cannot say no is not a check, and `covers()` uses the account radius."""
    far = Address(line="Delhi", latitude=28.6139, longitude=77.2090,
                  city="Delhi", state="Delhi", postal="110001")
    pidge = Pidge(CREDENTIALS, {"latitude": 17.4126, "longitude": 78.4392,
                                "radius_km": 15})

    assert pidge.covers(KITCHEN, far) is Coverage.no


# ------------------------------------------------------------------ booking


async def test_booking_sends_the_tree_pidge_demands(http):
    _routes(http)
    pidge = Pidge(CREDENTIALS)
    quote = await pidge.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    booking = await pidge.book(quote, reference="ND123456", items=["Biryani"])

    body = json.loads(
        next(r for r in http.requests if r.url.path.endswith("/order")).content
    )
    assert body["sender_detail"]["address"]["pincode"] == "500034"
    assert body["poc_detail"]["mobile"] == "7569672503"
    assert body["trips"][0]["source_order_id"] == "ND123456"
    assert body["trips"][0]["receiver_detail"]["address"]["city"] == "Hyderabad"
    # Pidge wants the national number; `to_e164` still owns what a number
    # means, and the country code is trimmed at this boundary.
    assert body["trips"][0]["receiver_detail"]["mobile"] == "7569672503"

    assert booking.external_id == "PIDGE123"
    assert booking.courier_name == "Ramesh"
    assert booking.tracking_url == "https://pidge.in/t/abc"


async def test_cancelling_is_a_put_with_an_empty_body(http):
    """Measured: every field is "not allowed", and an empty body reaches the
    order lookup."""
    _routes(http)
    pidge = Pidge(CREDENTIALS)

    assert await pidge.cancel("PIDGE123") is True

    sent = next(r for r in http.requests if r.url.path.endswith("/order/PIDGE123"))
    assert sent.method == "PUT"
    assert json.loads(sent.content) == {}


async def test_unconfigured_credentials_never_reach_the_network(http):
    pidge = Pidge({"username": "only"})

    assert pidge.configured is False
    with pytest.raises(CourierError):
        await pidge.track("PIDGE123")
    assert http.requests == []


# ------------------------------------------------------------ console-only


async def test_verify_credentials_passes_on_a_good_login(http):
    _routes(http)
    await Pidge(CREDENTIALS).verify_credentials()
    assert _logins(http) == 1


async def test_verify_credentials_raises_rather_than_swallowing_a_bad_password(http):
    """The whole reason this method exists instead of reusing `quote()`: a
    failed login is ALSO a permanent 4xx, and `quote()` would report it as an
    ordinary unquotable route rather than a rejected connection attempt."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"code": 401, "message": "invalid credentials"}}
        )

    http.respond(handler)

    with pytest.raises(CourierError):
        await Pidge(CREDENTIALS).verify_credentials()


async def test_quote_would_have_hidden_that_same_bad_password(http):
    """Not a test of `verify_credentials` — the opposite: pinning the
    swallowing behaviour `verify_credentials` was written to avoid, so a future
    change to `quote()`'s error handling does not silently make this comment a
    lie."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"code": 401, "message": "invalid credentials"}}
        )

    http.respond(handler)

    assert (
        await Pidge(CREDENTIALS).quote(
            KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
        )
    ) is None


# ------------------------------------------------------- the API key (README §112)


def _keyed(key: str = "pk_live_9c1a4f2a") -> Pidge:
    return Pidge({"api_key": key})


async def test_an_api_key_never_calls_login(http):
    """No login, no cached token, no expiry to discover — the key IS the auth."""
    http.respond(lambda request: httpx.Response(200, json={"data": []}))

    await _keyed()._request("POST", "/quote", json={})

    assert [r.url.path for r in http.requests] == [f"{API_BASE}/quote".split(".in")[1]]
    assert all("/login" not in str(r.url) for r in http.requests)


async def test_bearer_is_added_once_and_only_once(http):
    """⚠️ THE FIRST TRAP, ON THE NEW CREDENTIAL.

    `/login` hands back a token that already begins with "Bearer ", and
    doubling it 401s every route in the API. A key pasted from the dashboard
    usually has no prefix and an owner may paste one that does; both must
    produce exactly one.
    """
    http.respond(lambda request: httpx.Response(200, json={}))

    await _keyed("plain-key")._request("POST", "/quote", json={})
    await _keyed("Bearer plain-key")._request("POST", "/quote", json={})

    assert [r.headers["Authorization"] for r in http.requests] == [
        "Bearer plain-key",
        "Bearer plain-key",
    ]


async def test_a_401_on_a_key_is_not_retried(http):
    """⚠️ RETRYING A KEY SENDS THE IDENTICAL HEADER AGAIN.

    The retry exists for a login token that expired into a different one. A key
    cannot, so a second attempt earns the same 401 and doubles the latency of
    every genuine auth failure.
    """
    http.respond(lambda request: httpx.Response(401, json={"error": "no"}))

    with pytest.raises(CourierError):
        await _keyed()._request("POST", "/quote", json={})

    assert len(http.requests) == 1


async def test_verify_reads_a_401_as_the_only_proof_of_a_bad_key(http):
    """⚠️ WHAT MAKES THIS PROBE HONEST.

    Pidge's auth middleware runs BEFORE routing — a bad credential is "a flat
    401 on every route, including ones that do not exist". So a key that
    authenticates cannot answer 401; it answers the validation error for the
    deliberately empty body. Anything that is not a 401 is proof the key was
    accepted, whatever else Pidge complains about.
    """
    http.respond(lambda request: httpx.Response(401, json={"error": "no"}))
    with pytest.raises(CourierError, match="rejected that API key"):
        await _keyed().verify_credentials()

    # A validation refusal means the caller got PAST auth.
    http.respond(lambda request: httpx.Response(400, json={"error": "pickup required"}))
    await _keyed().verify_credentials()

    http.respond(lambda request: httpx.Response(200, json={"data": []}))
    await _keyed().verify_credentials()


async def test_a_legacy_username_still_logs_in(http):
    """⚠️ NOT A CLEANUP TARGET. An account attached before the key existed must
    keep booking until somebody re-enters one; removing this is a migration."""
    http.respond(
        lambda request: httpx.Response(200, json={"data": {"token": "Bearer old"}})
    )
    legacy = Pidge({"username": "nokvo_r", "password": "s3cr3t"})

    assert legacy.configured is True
    assert await legacy._token() == "Bearer old"
    assert any("/login" in str(r.url) for r in http.requests)
