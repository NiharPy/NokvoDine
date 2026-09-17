"""Shadowfax's wire format, and the courier that cannot be asked for a price.

EVERY FIXTURE HERE IS A CAPTURED LIVE RESPONSE from Shadowfax's staging
environment on 2026-08-30, against the NOKVO AI LLP account — including a real
order, `SF10000001OKP`. The first draft of this file was written from the
published blueprint, and going to the live API changed **five** things, which is
§53's lesson arriving on schedule.

What the documentation got wrong, and the tests that now pin it:

    validation failure is HTTP 200   the blueprint implies 400. It is 200 with
                                     {"message":"Failure","errors":…} — and
                                     `errors` is sometimes a string, sometimes
                                     a list.
    order_update is a FAKE cancel    200 "Request accepted." for "banana".
                                     The order does not move.
    create is not idempotent for us  a repeated client_order_id is refused, and
                                     the refusal carries the existing AWB
    rider_name / rider_contact       exist live, in no version of the docs
    serviceability is pincode-level  Bengaluru -> Delhi answers "true"

The traps, each with a test:

    "Token", not "Bearer"            verified live: Bearer 401s
    quote() makes NO network call    it is priced from a contract, not an API
    pickup_eta is None, never 0      a 0 wins every fan-out on silence
    rts_details is the RESTAURANT    "return to seller" means back to the kitchen
    product_value is RUPEES          live echo: 61_500 paise -> 615.0
    cancel() is always False         the route that looks like one lies
    the callback keys on awb_number  order_id is OUR code, not theirs
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import json

import httpx
import pytest

from app.delivery.base import Address, Booking, Courier, CourierError, Coverage
from app.delivery.shadowfax import (
    API_BASE,
    API_BASE_STAGING,
    STATUS_MAP,
    Shadowfax,
    _rate,
)

CREDENTIALS = {"api_token": "sfx_test_0000000000000000"}

#: A real negotiated shape: ₹45 covering the first 3 km, ₹9/km after, and the
#: road-distance correction measured in Hyderabad this session.
CARD = {
    "base_paise": 4500,
    "base_km": 3.0,
    "per_km_paise": 900,
    "road_factor": 1.4,
}
COVERAGE = {
    "latitude": 17.4126,
    "longitude": 78.4392,
    "radius_km": 15,
    "city": "Hyderabad",
    "state": "Telangana",
    "pincode": "500034",
    "rate_card": CARD,
}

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

# CAPTURED LIVE: POST /v3/clients/orders/ on staging, 2026-08-30. `615.0` is
# the 61_500 paise below, echoed back in rupees by Shadowfax itself.
CREATED = {
    "message": "Success",
    "errors": None,
    "data": {
        "id": 4302738,
        "client_name": "NOKVO AI LLP",
        "client_order_id": "NDSFX114851",
        "awb_number": "SF10000001OKP",
        "product_value": 615.0,
        "cod_amount": 0,
        "payment_mode": "prepaid",
        "order_date": "2026-08-30",
        "promised_delivery_date": None,
        "status_display": "New",
        "status": "new",
    },
}

# CAPTURED LIVE: GET /v4/clients/orders/SF10000001OKP/track/.
# ⚠️ `rider_name` and `rider_contact` are HERE and in no published blueprint.
TRACKED = {
    "message": "Success",
    "order_details": {
        "id": 4302738,
        "client_name": "NOKVO AI LLP",
        "client_order_id": "NDSFX114851",
        "awb_number": "SF10000001OKP",
        "product_value": 615.0,
        "status_display": "New",
        "status": "new",
        "customer_track_url": None,
        "rider_name": None,
        "rider_contact": None,
    },
    "tracking_details": [
        {"created": "2026-08-30T11:48:53Z", "location": "BLR_Domlur",
         "status_id": "new", "status": "New",
         "remarks": "Item New at BLR_Domlur", "awb_number": "SF10000001OKP"},
    ],
}

# The same order once a rider exists. Shape captured live; the two values are
# the only ones staging leaves null at `new`.
TRACKED_WITH_RIDER = {
    "message": "Success",
    "order_details": {
        **TRACKED["order_details"],
        "status": "ofd",
        "status_display": "Out For Delivery",
        "rider_name": "Ramesh K",
        "rider_contact": "9876543210",
        "customer_track_url": "https://exp.shadowfax.in/JdDYM6",
    },
}

# ⚠️ CAPTURED LIVE, AND ALL OF THEM ARE **HTTP 200**. The blueprint documents
# 400s. Note `errors` is a bare string in four of these and a LIST in the fifth,
# and that Shadowfax misspells "serviceble".
FAILURES = {
    "rts_details": {"message": "Failure", "errors": "Return details are Required"},
    "product_details": {"message": "Failure",
                        "errors": "Product details is Required"},
    "pincode": {"message": "Failure", "errors": "Customer Pincode is Required"},
    "contact": {"message": "Failure",
                "errors": ["Invalid Customer contact number"]},
    "unserviceable": {"message": "Failure",
                      "errors": "Invalid Delivery Pincode. Pincode 500033 is "
                                "not serviceble"},
}

# CAPTURED LIVE from /v3/clients/orders/cancel/.
# ⚠️ `responseCode` is in the BODY and disagrees with the HTTP status.
CANCEL = {
    "ok":      {"responseMsg": "Pickup request is cancelled successfully",
                "responseCode": 200},
    "already": {"responseMsg": "Pickup request is already cancelled",
                "responseCode": 200},
    # HTTP 400, but transient — a just-created order is not yet cancellable.
    # In no blueprint; found by cancelling seconds after booking.
    "processing": {"responseMsg": "Order is being processed. Please try "
                                  "cancelling after sometime",
                   "responseCode": 400},
    "bad_awb": {"responseMsg": "Please enter a valid AWB Number",
                "responseCode": 400},
    # Documented: HTTP 200 carrying 304 — cancelled at the next facility.
    "queued":  {"responseMsg": "Request is queued for cancellation.",
                "responseCode": 304},
    # Documented: HTTP 400 carrying 500 — Shadowfax's own "try again".
    "retry":   {"responseMsg": "Unable to cancel the request. Please try again!",
                "responseCode": 500},
}

# CAPTURED LIVE: the second create with a `client_order_id` already used.
DUPLICATE = {
    "message": "Failure",
    "errors": "Order for COID : NDDUPTEST01 is already created with "
              "AWB : SF1811301303OKP",
}

# The Push Callback API's payload, quoted verbatim.
CALLBACK = {
    "awb_number": "SF1234567890ABC",
    "event": "delivered",
    "comments": "Item Delivered at SFX TestHub",
    "event_timestamp": "2020-01-01 10:10:10",
    "order_id": "ABC1234567890",
    "client_id": "01",
}


def _routes(http, *, created=None, tracked=None, seen=None):
    """A mock that fails the way the REAL API fails.

    ⚠️ THE FIRST VERSION OF THIS RETURNED 400 FOR A BAD BODY, and that is not
    what Shadowfax does. Measured on staging, EVERY validation failure — missing
    block, bad phone, unserviceable pincode — comes back **HTTP 200** with
    `{"message":"Failure","errors": …}`. A mock that 400s would let a client
    that only checks `response.status_code` pass here and treat every refusal in
    production as a successful booking.

    It also enforces the create's duplicate rule, because that is the one that
    turns a lost response into an orphaned delivery.
    """
    placed = {} if seen is None else seen

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        # Verified live: Bearer, a bare token, and no header all 401.
        if not auth.startswith("Token "):
            return httpx.Response(
                401, json={"status": "FAILED",
                           "errorCode": "Authentication credentials not provided",
                           "message": "Authentication credentials not provided"}
            )

        if request.url.path.endswith("/orders/"):
            body = json.loads(request.content or b"{}")

            if not body.get("rts_details"):
                return httpx.Response(200, json=FAILURES["rts_details"])
            if not body.get("product_details"):
                return httpx.Response(200, json=FAILURES["product_details"])
            for block in ("customer_details", "pickup_details", "rts_details"):
                part = body.get(block) or {}
                if not part.get("pincode"):
                    return httpx.Response(200, json=FAILURES["pincode"])
                if len("".join(filter(str.isdigit, part.get("contact") or ""))) < 10:
                    return httpx.Response(200, json=FAILURES["contact"])

            coid = (body.get("order_details") or {}).get("client_order_id")
            if coid in placed:
                return httpx.Response(200, json={
                    "message": "Failure",
                    "errors": f"Order for COID : {coid} is already created "
                              f"with AWB : {placed[coid]}",
                })
            payload = created or CREATED
            placed[coid] = (payload.get("data") or {}).get("awb_number")
            return httpx.Response(200, json=payload)

        if request.url.path.endswith("/orders/cancel/"):
            rid = (json.loads(request.content or b"{}")).get("request_id")
            if rid == "SFTOTALLYFAKE":
                return httpx.Response(400, json=CANCEL["bad_awb"])
            if rid == "SFFRESH":
                return httpx.Response(400, json=CANCEL["processing"])
            if rid == "SFMOVING":
                return httpx.Response(200, json=CANCEL["queued"])
            if rid == "SFBROKEN":
                return httpx.Response(400, json=CANCEL["retry"])
            return httpx.Response(200, json=CANCEL["ok"])

        if "/track/" in request.url.path:
            if "NOSUCH" in request.url.path:
                # Live: a bad AWB really is a 400 here, unlike create.
                return httpx.Response(400, json={"message": "Invalid AWB Number"})
            return httpx.Response(200, json=tracked or TRACKED)

        return httpx.Response(404, text="Not Found")

    http.respond(handler)


def _sfx(coverage=None, credentials=None) -> Shadowfax:
    return Shadowfax(
        {**CREDENTIALS, **(credentials or {})},
        COVERAGE if coverage is None else coverage,
    )


# -------------------------------------------------------------------- auth


async def test_the_auth_scheme_is_token_not_bearer(http):
    """⚠️ THE PIDGE TRAP, MIRRORED.

    Shadowfax's blueprint is explicit: "The `Authorization` value itself
    contains the Word 'Token'". Sending `Bearer` — the reflex, and what the
    other two providers use — 401s everything.
    """
    _routes(http)
    quote = await _sfx().quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000
    )

    await _sfx().book(quote, reference="ND7K2M", items=["2 x Chicken Biryani"])

    sent = http.requests[-1]
    assert sent.headers["Authorization"] == f"Token {CREDENTIALS['api_token']}"
    assert not sent.headers["Authorization"].startswith("Bearer")


async def test_staging_is_a_different_host_not_a_flag(http):
    """Booking against the wrong environment either dispatches a rider nobody
    wanted or silently does nothing."""
    _routes(http)
    quote = await _sfx().quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    await _sfx(credentials={"staging": True}).book(quote, reference="ND7K2M")
    assert str(http.requests[-1].url).startswith(API_BASE_STAGING)

    await _sfx().book(quote, reference="ND7K2M")
    assert str(http.requests[-1].url).startswith(API_BASE)


async def test_an_unconfigured_account_refuses_rather_than_calling(http):
    _routes(http)
    from app.delivery.base import CourierUnavailable

    bare = Shadowfax({}, COVERAGE)
    assert bare.configured is False
    with pytest.raises(CourierUnavailable):
        await bare.track("SF1")
    assert http.requests == []


async def test_a_200_carrying_errors_is_still_a_refusal(http):
    """⚠️ HTTP 200 IS NOT SUCCESS ON ITS OWN.

    The blueprint's own success envelope carries an `errors` field, and the
    Pidge lesson — a 200 with `price: 0` for a 1,538 km journey — is that a
    provider's status code and its verdict are different questions.
    """
    http.respond(lambda r: httpx.Response(
        200, json={"message": "Failure", "errors": {"awb_number": "not found"}}
    ))
    with pytest.raises(CourierError) as caught:
        await _sfx().track("SF-nope")
    assert caught.value.permanent is True


# ------------------------------------------------- quoting without a quote API


async def test_quote_makes_no_network_call_at_all(http):
    """⚠️ THE DEFINING PROPERTY OF THIS COURIER.

    Shadowfax publishes no quote endpoint, so the price comes from the
    contracted rate card on the account. The consequence is worth pinning: this
    courier can never miss `dispatch.py`'s 2.0s fan-out deadline, never time
    out, and never open a circuit while quoting.
    """
    http.respond(lambda r: pytest.fail(f"quote() called the network: {r.url}"))

    quote = await _sfx().quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000
    )

    assert quote is not None
    assert http.requests == []


async def test_no_rate_card_declines_rather_than_guessing(http):
    """A fabricated fee would be the §53 mistake with money attached: the router
    would rank a number nobody agreed to, and every order's booked fee would
    diverge from its quote with no explanation."""
    http.respond(lambda r: httpx.Response(200, json={}))
    unpriced = {k: v for k, v in COVERAGE.items() if k != "rate_card"}

    quote = await _sfx(coverage=unpriced).quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=50_000
    )

    # A decline, not an error — the router just has one fewer candidate.
    assert quote is None


async def test_a_missing_rate_card_does_not_make_the_account_unusable():
    """`configured` is about credentials, not pricing. An in-flight delivery
    must keep being tracked even if someone clears the rate card."""
    unpriced = {k: v for k, v in COVERAGE.items() if k != "rate_card"}
    assert _sfx(coverage=unpriced).configured is True


async def test_the_pickup_eta_is_none_and_never_zero(http):
    """⚠️ THE BUG THIS EXACT NETWORK ALREADY CAUSED ONCE.

    Shadowfax reports no rider ETA anywhere. Through Pidge it returns a null
    `pickup_min`, which was flattened to 0 and scored ₹0 of lateness against
    Uber's honest 25 minutes — the courier that said least won. `None` is what
    lets `router.UNKNOWN_PICKUP_MINUTES` price the silence instead.
    """
    http.respond(lambda r: httpx.Response(200, json={}))
    quote = await _sfx().quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )

    assert quote.pickup_eta_minutes is None
    assert quote.pickup_eta_minutes != 0


async def test_the_router_prices_that_silence_rather_than_rewarding_it():
    """The end-to-end consequence, asserted where it actually matters."""
    from app.delivery.router import UNKNOWN_PICKUP_MINUTES, _eta
    from app.delivery.base import Quote

    silent = Quote(provider="shadowfax", external_id="", fee_paise=9000,
                   pickup_eta_minutes=None)
    assert _eta(silent) == UNKNOWN_PICKUP_MINUTES
    assert _eta(silent) > 0


# -------------------------------------------------------------------- money


def test_the_rate_card_is_integer_paise_through_decimal():
    """README §5: money is integer paise and no float touches it.

    The distance is unavoidably a float, so the multiplication happens in
    `Decimal` and lands on an integer exactly once.
    """
    # 3 km included, so the base fare alone.
    assert _rate(CARD, 3.0) == 4500
    # 8 km: 4500 + 5 * 900.
    fee = _rate(CARD, 8.0)
    assert fee == 9000
    assert isinstance(fee, int)


def test_a_fractional_kilometre_does_not_lose_a_rupee():
    """The `int(1.15 * 100)` failure, in its rate-card form."""
    card = {"base_paise": 0, "base_km": 0, "per_km_paise": 100}
    assert _rate(card, 1.15) == 115


def test_the_minimum_is_a_floor_not_an_addition():
    card = {**CARD, "min_paise": 8000}
    assert _rate(card, 1.0) == 8000
    assert _rate(card, 8.0) == 9000


async def test_road_factor_converts_straight_line_to_the_billed_distance(http):
    """⚠️ `distance_km` IS HAVERSINE; A RIDER DRIVES ROADS.

    Measured in Hyderabad this session, road distance ran ~1.4x straight-line.
    A card copied off a road-distance contract and applied to straight-line
    kilometres under-prices every single delivery by about that factor.
    """
    http.respond(lambda r: httpx.Response(200, json={}))

    with_factor = await _sfx().quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    flat = await _sfx(
        coverage={**COVERAGE, "rate_card": {**CARD, "road_factor": 1.0}}
    ).quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)

    assert with_factor.raw["billable_km"] > with_factor.raw["straight_line_km"]
    assert with_factor.fee_paise >= flat.fee_paise


async def test_a_journey_past_the_contracted_maximum_is_declined(http):
    http.respond(lambda r: httpx.Response(200, json={}))
    quote = await _sfx(
        coverage={**COVERAGE, "rate_card": {**CARD, "max_km": 1.0}}
    ).quote(KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1)
    assert quote is None


# ----------------------------------------------------------------- coverage


def test_an_ungeocoded_address_is_unquotable_not_no():
    """`app/delivery/base.py:Coverage` — "we have not geocoded you yet" must
    never become "we do not deliver to you"."""
    nowhere = Address(line="somewhere", city="Hyderabad", state="Telangana",
                      postal="500033")
    assert _sfx().covers(KITCHEN, nowhere) is Coverage.unquotable


def test_a_dropoff_without_a_pincode_is_unquotable():
    """⚠️ THE PIDGE LESSON, REPEATED BECAUSE THE COST IS THE SAME.

    Create requires a 6-digit pincode at both ends. Saying so at COVERAGE time
    means the order quietly takes another courier — rather than being quoted,
    ranked, won, and then failing at booking with the food already cooking.
    """
    unresolved = Address(line="Jubilee Hills", latitude=17.42, longitude=78.41)
    assert _sfx().covers(KITCHEN, unresolved) is Coverage.unquotable


def test_the_kitchen_pincode_may_come_from_the_account():
    """`restaurants` has no city/state/pincode columns — two providers now need
    them, and they still live on the courier account rather than becoming three
    columns for a fact only couriers care about."""
    bare_kitchen = Address(line="Road No 12", latitude=17.4126, longitude=78.4392,
                           name="Deccan Dum", phone="7569672503")
    assert _sfx().covers(bare_kitchen, DOOR) is Coverage.yes


def test_outside_the_radius_is_no():
    far = Address(line="Connaught Place, New Delhi", latitude=28.63,
                  longitude=77.22, city="New Delhi", state="Delhi",
                  postal="110001")
    assert _sfx().covers(KITCHEN, far) is Coverage.no


def test_serviceability_is_never_called(http):
    """`covers()` is the local pre-filter. One that made a request would defeat
    its own purpose (`base.py:Courier.covers`)."""
    http.respond(lambda r: pytest.fail(f"covers() called the network: {r.url}"))
    _sfx().covers(KITCHEN, DOOR)
    assert http.requests == []


# ----------------------------------------------------------------- booking


async def _booked(http, items=None):
    _routes(http)
    sfx = _sfx()
    quote = await sfx.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=61_500
    )
    booking = await sfx.book(quote, reference="ND7K2M", items=items)
    import json as _json
    body = _json.loads(
        next(r for r in http.requests if r.url.path.endswith("/orders/")).content
    )
    return booking, body


async def test_the_create_body_satisfies_shadowfaxs_own_validation(http):
    """The mock refuses exactly what the real API documents as required, so a
    body that forgets a block fails here rather than in production."""
    booking, body = await _booked(http, items=["2 x Chicken Biryani"])

    assert booking.external_id == "SF10000001OKP"
    assert set(body) >= {"order_details", "customer_details", "pickup_details",
                         "rts_details", "product_details"}


async def test_rts_details_is_the_restaurant_not_the_diner(http):
    """⚠️ THE MOST DANGEROUS FIELD IN THE BODY.

    "Return to seller" is an e-commerce idea — where an undelivered parcel goes.
    For food that is back to the kitchen. The field names invite the diner's
    address, and sending it would tell Shadowfax to return a failed delivery to
    the person who never received it.
    """
    _, body = await _booked(http)

    assert body["rts_details"]["address_line_1"] == KITCHEN.line
    assert body["rts_details"]["pincode"] == 500034
    assert body["rts_details"]["address_line_1"] != DOOR.line
    assert body["customer_details"]["address_line_1"] == DOOR.line


async def test_product_value_is_rupees_because_we_hold_paise(http):
    """Shadowfax's own example is `"product_value": 515` — a rupee figure."""
    _, body = await _booked(http)
    # ₹615.00 of food, passed in as 61_500 paise.
    assert body["order_details"]["product_value"] == 615


async def test_it_never_asks_a_rider_to_collect_cash(http):
    """There is no payment system in this codebase — `notify.py` tells a
    cancelled diner "You haven't been charged". A COD delivery would create a
    settlement obligation to Shadowfax that nothing here could reconcile."""
    _, body = await _booked(http)
    assert body["order_details"]["payment_mode"] == "Prepaid"
    assert body["order_details"]["cod_amount"] == 0


async def test_contacts_are_ten_digits_and_pincodes_are_numbers(http):
    """Shadowfax wants "10 (minimum) digit phone number" and types `pincode` as
    a number. `to_e164` stays the one place a number becomes canonical; this is
    a boundary conversion, not a second normaliser."""
    _, body = await _booked(http)

    assert body["customer_details"]["contact"] == "7569672503"
    assert body["pickup_details"]["contact"] == "7569672503"
    assert body["customer_details"]["pincode"] == 500033
    assert isinstance(body["customer_details"]["pincode"], int)


async def test_the_manifest_becomes_product_details(http):
    _, body = await _booked(http, items=["2 x Chicken Biryani", "1 x Raita"])
    assert [p["sku_name"] for p in body["product_details"]] == [
        "2 x Chicken Biryani", "1 x Raita"
    ]


async def test_an_order_with_no_lines_still_books_under_its_code(http):
    """`product_details` requires at least one entry with an `sku_name`."""
    _, body = await _booked(http, items=[])
    assert body["product_details"] == [{"sku_name": "Order ND7K2M", "price": 0}]


async def test_the_booked_fee_is_the_contracted_price(http):
    """Shadowfax never states a delivery fee, so the rate card's number carries
    through — otherwise `deliveries.booked_fee_paise` would be zero on every
    row and "did routing save us money" would be unanswerable."""
    booking, _ = await _booked(http)
    assert booking.fee_paise > 0


async def test_booking_without_addresses_is_a_permanent_refusal(http):
    from app.delivery.base import Quote

    _routes(http)
    with pytest.raises(CourierError) as caught:
        await _sfx().book(
            Quote(provider="shadowfax", external_id="", fee_paise=4500,
                  pickup_eta_minutes=None),
            reference="ND7K2M",
        )
    assert caught.value.permanent is True


# ---------------------------------------------------------------- cancelling


async def test_cancel_reads_the_body_code_not_the_http_status(http):
    """⚠️ THE VERDICT IS `responseCode`, AND IT DISAGREES WITH THE STATUS.

    A 200 can carry 304 (queued — the shipment is moving and will be stopped at
    the next facility) and a 400 can carry 500 (transient). Reading
    `response.status_code` alone gets both backwards.
    """
    _routes(http)
    assert await _sfx().cancel("SF10000001OKP") is True
    # 200 + 304: a real cancellation, just not an instant one. Reporting this as
    # a failure would have the dispatcher book a second courier for food nobody
    # is carrying.
    assert await _sfx().cancel("SFMOVING") is True


async def test_cancelling_twice_is_safe(http):
    """Measured live: the second answers "already cancelled"."""
    _routes(http)
    sfx = _sfx()
    assert await sfx.cancel("SF10000001OKP") is True
    assert await sfx.cancel("SF10000001OKP") is True


async def test_a_just_booked_order_is_not_yet_cancellable_and_that_is_not_a_no(http):
    """⚠️ TRANSIENT DRESSED AS PERMANENT, AND IN NO BLUEPRINT.

    Cancelling seconds after booking returns
    `400 "Order is being processed. Please try cancelling after sometime"`.
    That reads exactly like "too late" — and `False` means "the food is already
    delivered, there is nothing to undo". Returning it would tell the dispatcher
    a live delivery could not be stopped when moments later it could. Measured:
    the same AWB cancels cleanly on the retry.
    """
    _routes(http)
    with pytest.raises(CourierError) as caught:
        await _sfx().cancel("SFFRESH")
    assert caught.value.permanent is False


async def test_shadowfaxs_own_try_again_is_retryable_too(http):
    _routes(http)
    with pytest.raises(CourierError) as caught:
        await _sfx().cancel("SFBROKEN")
    assert caught.value.permanent is False


async def test_an_unknown_awb_is_a_plain_no(http):
    """Nothing to cancel. `Courier.cancel` defines False as exactly this."""
    _routes(http)
    assert await _sfx().cancel("SFTOTALLYFAKE") is False


def test_the_transient_matcher_does_not_swallow_a_real_refusal():
    from app.delivery.shadowfax import _retryable

    assert _retryable(CANCEL["processing"]["responseMsg"]) is True
    assert _retryable(CANCEL["retry"]["responseMsg"]) is True
    assert _retryable(CANCEL["bad_awb"]["responseMsg"]) is False
    assert _retryable("Order cannot be cancelled. Invalid state.") is False


async def test_order_update_is_never_used_as_a_cancel(http):
    """⚠️ THE ROUTE THAT LIES.

    `/v1/clients/order_update/` answered `200 {"message":"Request accepted."}`
    to a status of `"banana"` and left the order at `new`. It is convincing
    because it DOES validate an unknown AWB and the documented rts/rto
    transition. Nothing in this client may call it.
    """
    _routes(http)
    await _sfx().cancel("SF10000001OKP")
    assert not any("order_update" in str(r.url) for r in http.requests)


# ----------------------------------------------------------------- tracking


async def test_track_reads_the_v4_envelope(http):
    _routes(http)
    booking = await _sfx().track("SF10000001OKP")

    assert booking.external_id == "SF10000001OKP"
    assert booking.status == "booked"           # live `new`
    # Staging leaves these null at `new`; the rider variant is asserted below.
    assert booking.tracking_url is None


async def test_the_awb_is_the_handle_not_the_numeric_id(http):
    """⚠️ `deliveries.external_id` HOLDS THE AWB.

    Both the tracking route and the push callback are keyed on it. Storing the
    numeric `id` instead would leave every webhook unmatchable — and the
    response carries both, so the wrong one is right there to pick.
    """
    _routes(http)
    booking = await _sfx().track("SF10000001OKP")
    assert booking.external_id != str(TRACKED["order_details"]["id"])


async def test_the_rider_is_read_from_fields_no_blueprint_documents(http):
    """⚠️ FOUND ONLY BY CALLING IT.

    `rider_name` and `rider_contact` appear in the live v4 track response and in
    no published version of the API. Reading the documentation alone would have
    concluded this provider never names its courier — and the console would have
    shown a restaurant an empty "who is coming" for the life of the integration.
    """
    _routes(http, tracked=TRACKED_WITH_RIDER)
    booking = await _sfx().track("SF10000001OKP")

    assert booking.courier_name == "Ramesh K"
    assert booking.courier_phone == "9876543210"
    assert booking.tracking_url == "https://exp.shadowfax.in/JdDYM6"


async def test_an_unallocated_order_names_nobody(http):
    """Null until a rider exists — and an empty string is not a name."""
    _routes(http)
    booking = await _sfx().track("SF10000001OKP")
    assert booking.courier_name is None
    assert booking.courier_phone is None


def test_pickup_advances_the_order_and_hub_scans_do_not_undo_it():
    """`picked` is the moment the food leaves the kitchen. Everything after it
    maps no earlier, so a hub scan cannot walk the order backwards."""
    assert STATUS_MAP["picked"] == "picked_up"
    assert STATUS_MAP["ofd"] == "picked_up"
    assert STATUS_MAP["delivered"] == "delivered"
    assert STATUS_MAP["new"] == "booked"
    # Return-to-seller is a delivery that did not happen, from the diner's side.
    assert STATUS_MAP["rts_d"] == "cancelled"


# ----------------------------------------------------------------- callback


def test_the_callback_keys_on_the_awb_not_our_own_order_id():
    """⚠️ `order_id` IS THE VALUE WE SENT.

    It is our order code, echoed back. Matching on it would look like it worked
    while resolving against the wrong column — `deliveries.external_id` holds
    the AWB.
    """
    from app.api.delivery import _read_shadowfax

    external_id, mapped, booking = _read_shadowfax(CALLBACK)

    assert external_id == "SF1234567890ABC"
    assert external_id != CALLBACK["order_id"]
    assert mapped.value == "delivered"
    assert isinstance(booking, Booking)


def test_an_unmapped_hub_event_is_ignored_rather_than_guessed():
    """Shadowfax's vocabulary carries states a food delivery never reaches. An
    unmapped one is a hub scan that means nothing to a diner."""
    from app.api.delivery import _read_shadowfax

    # `item_manifested` and `bag_in_transit` appear in real tracking histories
    # and mean nothing outside a warehouse.
    for event in ("item_manifested", "bag_in_transit", "bag_received", ""):
        assert _read_shadowfax({**CALLBACK, "event": event}) == (None, None, None)


def test_a_callback_with_no_awb_is_dropped():
    from app.api.delivery import _read_shadowfax

    assert _read_shadowfax({"event": "delivered"}) == (None, None, None)


def test_the_callback_does_not_read_free_text_from_the_rider_app():
    """`comments` is free text that would end up rendered somewhere. The status
    is the only field this route acts on."""
    from app.api.delivery import _read_shadowfax

    _, _, booking = _read_shadowfax(
        {**CALLBACK, "comments": "<script>alert(1)</script>"}
    )
    assert "script" not in str(booking.raw)


# ------------------------------------------------------------------- the seam


def test_shadowfax_really_subclasses_the_courier_abc():
    """The `FakeChannel` reasoning: add a member to `Courier` and this fails
    loudly at construction rather than quietly exercising an interface that no
    longer exists."""
    assert issubclass(Shadowfax, Courier)
    assert Shadowfax(CREDENTIALS).name == "shadowfax"


def test_the_registry_builds_it_and_the_enum_stores_it(monkeypatch):
    """A provider the enum does not know about is one the database refuses.

    ⚠️ THE PROVIDER IS TURNED BACK ON FOR THIS TEST (README §145). Shadowfax is
    out of rotation platform-wide, so `build_courier` returns None for it by
    configuration — which is `tests/delivery/test_registry.py`'s subject, not
    this file's. Here the question is whether the ADAPTER still assembles from
    an account row, and that has to stay answerable for the day couriers return.
    """
    from app.core.config import settings
    from app.delivery.registry import build_courier
    from app.models.delivery import CourierAccount, CourierProvider

    assert CourierProvider("shadowfax") is CourierProvider.shadowfax

    monkeypatch.setattr(
        settings, "delivery_providers_enabled",
        [*settings.delivery_providers_enabled, "shadowfax"],
    )

    from app.core import crypto

    if not crypto.configured():
        pytest.skip("CREDENTIALS_KEY unset")
    account = CourierAccount(
        restaurant_id=1,
        provider=CourierProvider.shadowfax,
        credentials_encrypted=crypto.encrypt_json(CREDENTIALS),
        coverage=COVERAGE,
    )
    courier = build_courier(account)
    assert isinstance(courier, Shadowfax)
    assert courier.configured is True


# ------------------------------------ what the live API disproved (2026-08-30)


async def test_a_validation_failure_arrives_as_http_200(http):
    """⚠️ THE SINGLE MOST IMPORTANT THING ABOUT THIS API.

    The blueprint documents 400s. Measured on staging, EVERY validation failure
    is **HTTP 200** carrying `{"message":"Failure","errors": …}`:

        no rts_details       200  "Return details are Required"
        no product_details   200  "Product details is Required"
        no pincode           200  "Customer Pincode is Required"
        bad phone            200  ["Invalid Customer contact number"]
        dead pincode         200  "Invalid Delivery Pincode. … not serviceble"

    A client that trusted the status code would treat every one of those as a
    successful booking and hand the diner a delivery that does not exist.
    """
    for label, payload in FAILURES.items():
        http.respond(lambda r, p=payload: httpx.Response(200, json=p))
        with pytest.raises(CourierError) as caught:
            await _sfx().track("SF10000001OKP")
        assert caught.value.permanent is True, label


def test_the_errors_field_is_sometimes_a_string_and_sometimes_a_list():
    """Four of the five captured failures are a bare string; the phone one is a
    list. Anything that indexed or `.join`ed it would break on the other."""
    assert isinstance(FAILURES["pincode"]["errors"], str)
    assert isinstance(FAILURES["contact"]["errors"], list)


async def test_a_repeated_reference_adopts_the_existing_delivery(http):
    """⚠️ THE RETRY THAT WOULD OTHERWISE ORPHAN A REAL DELIVERY.

    Measured: a second create with one `client_order_id` is refused, and the
    refusal names the AWB that already exists. Shadowfax will not double-
    dispatch — but if OUR first request succeeded and its response was lost (a
    timeout, a redeploy mid-flight), the dispatcher retries, gets a permanent
    error, and abandons a delivery a rider is genuinely coming for.
    """
    _routes(http)
    sfx = _sfx()
    quote = await sfx.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=61_500
    )

    first = await sfx.book(quote, reference="ND7K2M", items=["1 x Biryani"])
    second = await sfx.book(quote, reference="ND7K2M", items=["1 x Biryani"])

    assert second.external_id == first.external_id
    # And the contracted price survives the adoption — `track()` reports no fee,
    # so a naive recovery would record a free delivery.
    assert second.fee_paise == quote.fee_paise


def test_the_awb_is_recovered_from_shadowfaxs_own_refusal_text():
    """Parsing an error string is ugly and is the only handle offered."""
    from app.delivery.shadowfax import _existing_awb

    assert _existing_awb(DUPLICATE["errors"]) == "SF1811301303OKP"
    assert _existing_awb("some unrelated failure") is None
    assert _existing_awb("") is None


async def test_an_unrelated_permanent_failure_still_raises(http):
    """The recovery must be narrow. Adopting on any error would turn a genuine
    rejection into a phantom booking."""
    http.respond(lambda r: httpx.Response(200, json=FAILURES["unserviceable"]))
    sfx = _sfx()
    quote = await sfx.quote(
        KITCHEN, DOOR, pickup_ready_at=READY, order_value_paise=1
    )
    with pytest.raises(CourierError):
        await sfx.book(quote, reference="ND7K2M")


async def test_a_bad_awb_really_is_a_400_on_track(http):
    """Create fails at 200; track fails at 400. The two are not consistent, so
    both paths have to be handled — this pins the second."""
    _routes(http)
    with pytest.raises(CourierError) as caught:
        await _sfx().track("SFNOSUCHAWB")
    assert caught.value.permanent is True
