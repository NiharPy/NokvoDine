"""`/api/delivery/*` — a restaurant's own delivery setup, over HTTP.

Same shape `tests/api/conftest.py`'s docstrings insist on everywhere else: a
real session cookie via `sign_in`, never `dependency_overrides` on the thing
under test, and Pidge's own HTTP faked with `httpx.MockTransport` so request
construction is genuinely exercised rather than a mock's recorded kwargs.
"""

from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.db import get_session
from app.models import Restaurant, UserRole
from app.wallet import service as wallet_service


@pytest_asyncio.fixture
async def app(db):
    """Only what this file needs: sign-in, and the router under test."""
    from fastapi import FastAPI

    from app.api.auth import router as auth_router
    from app.api.courier import router as courier_router

    application = FastAPI()
    application.include_router(auth_router)
    application.include_router(courier_router)
    application.dependency_overrides[get_session] = lambda: db
    return application


@pytest_asyncio.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest.fixture
def pidge_http(monkeypatch):
    """Route every httpx call through a handler this test controls, the same
    shape as `tests/api/conftest.py:graph` and `tests/delivery/conftest.py:http`
    — duplicated rather than imported, because pytest does not share fixtures
    across sibling conftests."""

    class Recorder:
        def __init__(self) -> None:
            self.requests: list[httpx.Request] = []
            self.handler = lambda request: httpx.Response(
                200, json={"data": {"token": "Bearer test-token"}}
            )

        def respond(self, handler) -> None:
            self.handler = handler

        def fails_with(self, status_code: int, message: str) -> None:
            self.handler = lambda request: httpx.Response(
                status_code, json={"error": {"message": message}}
            )

    recorder = Recorder()
    real_client = httpx.AsyncClient

    def _factory(*args, **kwargs):
        def _handle(request: httpx.Request) -> httpx.Response:
            recorder.requests.append(request)
            return recorder.handler(request)

        kwargs["transport"] = httpx.MockTransport(_handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _factory)
    return recorder


# ⚠️ THE KEY, AND NOTHING ELSE. The address used to travel with it; it now
# comes off the restaurant row — see `_located` below and README §113.
# ⚠️ THE PAIR `/login` ACTUALLY WANTS. A single key was asked for for a
# while on an unmeasured assumption; `/login` still answers an empty body
# with `"username" is required, "password" is required`.
CONNECT_BODY = {"username": "nokvo-dine", "password": "pk_live_test_9c1a4f2a"}


async def _located(db, restaurant):
    """Give the restaurant the address a courier is sent to.

    Connecting refuses without one, deliberately: a Pidge account with no
    pickup point cannot quote or book, and failing at connect time is the only
    moment anybody is looking.
    """
    restaurant.latitude = 17.4126
    restaurant.longitude = 78.4392
    restaurant.delivery_radius_km = 8
    restaurant.pickup_address = "Road No 12, Banjara Hills, Hyderabad"
    restaurant.city = "Hyderabad"
    restaurant.state = "Telangana"
    restaurant.postal_code = "500034"
    await db.commit()
    return restaurant


async def _owner(client, make_user, restaurant, sign_in):
    user = await make_user("Owner", role=UserRole.owner, restaurant=restaurant)
    sign_in(client, user)
    return user


# ------------------------------------------------------------------- GET


async def test_a_restaurant_with_nothing_connected_reads_as_such(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.get("/api/delivery")

    assert response.status_code == 200
    body = response.json()
    # ⚠️ WAS `False` UNTIL README §145. Every restaurant is on its own rider now
    # — the column defaults true — so "nothing connected" no longer means "a
    # courier will carry it", it means there is no courier to connect.
    assert body["self_delivery"] is True
    assert body["partner"] is None
    # Computed behind `if not self_delivery`, which is never true any more.
    assert body["wallet_hold"] is None


# --------------------------------------------------------------- connecting


async def test_connecting_with_bad_credentials_stores_nothing(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    await _owner(client, make_user, restaurant, sign_in)
    pidge_http.fails_with(401, "invalid credentials")

    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert response.status_code == 400
    assert "s3cr3t-p4ssword" not in response.text

    from sqlalchemy import select

    from app.models.delivery import CourierAccount

    rows = (await db.execute(select(CourierAccount))).scalars().all()
    assert rows == [], "a rejected probe must leave no row behind"


async def test_connecting_with_a_good_key_never_echoes_it(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)

    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert response.status_code == 200
    assert "s3cr3t-p4ssword" not in response.text
    body = response.json()
    partner = body["partner"]
    assert partner["connected"] is True
    assert partner["credential_masked"] == "••••4f2a"
    # Connecting is not agreeing to use it — same distinction
    # `courier_accounts.enabled`'s docstring draws.
    assert partner["enabled"] is False
    assert partner["verified_at"] is not None
    assert partner["coverage"]["city"] == "Hyderabad"


async def test_a_second_connect_replaces_the_first_and_clears_stale_state(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    from sqlalchemy import select

    from app.models.delivery import CourierAccount, CourierProvider

    await _owner(client, make_user, restaurant, sign_in)

    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)

    account = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id,
                CourierAccount.provider == CourierProvider.pidge,
            )
        )
    ).scalar_one()
    account.funds_exhausted_at = account.created_at
    account.consecutive_failures = 2
    await db.commit()

    response = await client.put(
        "/api/delivery/partner", json={**CONNECT_BODY, "password": "pk_live_replaced_e777"}
    )

    assert response.status_code == 200
    body = response.json()["partner"]
    assert body["credential_masked"] == "••••e777"
    assert body["funds_exhausted_at"] is None

    rows = (
        await db.execute(
            select(CourierAccount).where(CourierAccount.restaurant_id == restaurant.id)
        )
    ).scalars().all()
    assert len(rows) == 1, "connecting again must not create a second account"


# -------------------------------------------------------------- enable/probe


async def test_enabling_before_connecting_is_refused(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch("/api/delivery/partner", json={"enabled": True})

    assert response.status_code == 409


async def test_enable_then_disable(client, db, restaurant, make_user, sign_in, pidge_http):
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)

    on = await client.patch("/api/delivery/partner", json={"enabled": True})
    assert on.json()["partner"]["enabled"] is True

    off = await client.patch("/api/delivery/partner", json={"enabled": False})
    assert off.json()["partner"]["enabled"] is False


async def test_disconnecting_removes_the_account(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    await _owner(client, make_user, restaurant, sign_in)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)

    response = await client.delete("/api/delivery/partner")

    assert response.status_code == 200
    assert response.json()["partner"] is None

    again = await client.get("/api/delivery")
    assert again.json()["partner"] is None


@pytest.fixture
def pidge_in_rotation(monkeypatch):
    """⚠️ PIDGE IS OUT OF ROTATION PLATFORM-WIDE (README §145). The probe asks
    `registry.build_courier` for a live courier and gets None without this, so
    the endpoint answers 503 before it reaches the behaviour these tests are
    about. Whether a courier is in rotation belongs to
    `tests/delivery/test_registry.py`; whether the probe works when one is
    belongs here, and has to stay answerable for the day couriers come back.
    """
    from app.core.config import settings

    monkeypatch.setattr(
        settings, "delivery_providers_enabled",
        [*settings.delivery_providers_enabled, "pidge"],
    )


async def test_the_probe_is_the_i_topped_up_button(
    client, db, restaurant, make_user, sign_in, pidge_http, pidge_in_rotation
):
    from sqlalchemy import select

    from app.models.delivery import CourierAccount

    await _owner(client, make_user, restaurant, sign_in)

    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)
    account = (
        await db.execute(
            select(CourierAccount).where(CourierAccount.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    account.funds_exhausted_at = account.created_at
    account.funds_warned_at = account.created_at
    await db.commit()

    response = await client.post("/api/delivery/partner/probe")

    assert response.status_code == 200
    body = response.json()["partner"]
    assert body["funds_exhausted_at"] is None


async def test_a_failed_probe_leaves_the_hold_alone(
    client, db, restaurant, make_user, sign_in, pidge_http, pidge_in_rotation
):
    from sqlalchemy import select

    from app.models.delivery import CourierAccount

    from datetime import UTC, datetime, timedelta

    from app.core import crypto
    from app.delivery.pidge import TOKEN_TTL

    await _owner(client, make_user, restaurant, sign_in)

    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)
    account = (
        await db.execute(
            select(CourierAccount).where(CourierAccount.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    account.funds_exhausted_at = account.created_at
    # Force a REAL re-login: `connect_partner` stores the token it just
    # fetched, and without this the probe would answer from that still-fresh
    # cache and never touch the network this test controls.
    stored = crypto.decrypt_json(account.credentials_encrypted)
    stored["token_fetched_at"] = (
        datetime.now(UTC) - TOKEN_TTL - timedelta(minutes=1)
    ).isoformat()
    account.credentials_encrypted = crypto.encrypt_json(stored)
    await db.commit()

    pidge_http.fails_with(401, "invalid credentials")
    response = await client.post("/api/delivery/partner/probe")

    assert response.status_code == 400
    await db.refresh(account)
    assert account.funds_exhausted_at is not None, (
        "a probe that could not even authenticate must not claim funds are back"
    )


# ------------------------------------------------------------------- mode


async def test_saving_the_mode_without_a_rate_is_refused(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch(
        "/api/delivery/mode", json={"self_delivery": True}
    )

    assert response.status_code == 400
    assert "delivery rate" in response.text.lower()
    # The bound is named in the refusal, per kilometre — an owner who has to
    # choose a number should be told what the ceiling is in the same breath.
    assert "per km" in response.text.lower()


async def test_saving_a_rate_works(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch(
        "/api/delivery/mode",
        json={"self_delivery": True, "self_delivery_per_km_paise": 800},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["self_delivery"] is True
    assert body["self_delivery_per_km_paise"] == 800


async def test_a_funded_wallet_no_longer_blocks_anything(
    client, db, restaurant, make_user, sign_in
):
    """⚠️ THREE TESTS USED TO LIVE HERE, AND THE RULE THEY GUARDED IS GONE
    (README §145). It refused the switch to in-house while the delivery wallet
    held money, on the reasoning that the balance was prepaid to couriers and
    had to be spent down first; it surfaced the same reason on GET so an owner
    saw it on the page rather than as a failed click; and it never blocked the
    move back to a courier.

    With no couriers left, "spend it down first" can never be satisfied, so the
    rule would refuse the only mode there is. The balance is money owed back
    instead — migration `c81f4a27e6d3` refuses to run while one exists, which
    puts that decision in front of a human before the cutover rather than in
    front of a restaurant after it. `tests/api/test_wallet_switch.py` carries
    the rest of this inversion.
    """
    await _owner(client, make_user, restaurant, sign_in)
    purse = await wallet_service.open_wallet(db, restaurant.id)
    await wallet_service.credit(db, purse, 12_000, payment_id="pay_1")
    await db.commit()

    response = await client.patch(
        "/api/delivery/mode",
        json={"self_delivery": True, "self_delivery_per_km_paise": 0},
    )

    assert response.status_code == 200
    assert response.json()["self_delivery"] is True
    assert response.json()["wallet_hold"] is None


async def test_asking_for_a_courier_is_refused(
    client, db, restaurant, make_user, sign_in
):
    """The one refusal `/mode` still has, and the reason it exists: a
    restaurant with the switch off matches neither dispatch path, so its food
    is cooked with nobody assigned and no row written to say so."""
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch(
        "/api/delivery/mode", json={"self_delivery": False}
    )

    assert response.status_code == 400
    assert "in-house only" in response.text

    # `set_mode` refuses before it mutates anything; prove nothing survived.
    await db.rollback()
    await db.refresh(restaurant)
    assert restaurant.self_delivery is True


# ------------------------------------------------------------------ tenancy


async def test_another_restaurants_delivery_settings_are_unreachable(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)

    stranger = Restaurant(slug="stranger", name="Stranger's Kitchen")
    db.add(stranger)
    await db.commit()
    await db.refresh(stranger)
    other_owner = await make_user("Other Owner", role=UserRole.owner, restaurant=stranger)
    sign_in(client, other_owner)

    response = await client.get("/api/delivery")

    assert response.status_code == 200
    assert response.json()["partner"] is None, (
        "signing in as another restaurant must never see the first one's Pidge account"
    )


# ---------------------------------------------------------------- location


async def test_setting_location_updates_the_radius_check_inputs(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch(
        "/api/delivery/location",
        json={"latitude": 17.4239, "longitude": 78.4738, "delivery_radius_km": 8},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["latitude"] == 17.4239
    assert body["longitude"] == 78.4738
    assert body["delivery_radius_km"] == 8

    await db.refresh(restaurant)
    assert (restaurant.latitude, restaurant.longitude) == (17.4239, 78.4738)
    assert restaurant.delivery_radius_km == 8


async def test_omitted_location_fields_are_left_unchanged(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)
    await client.patch(
        "/api/delivery/location",
        json={"latitude": 17.4239, "longitude": 78.4738, "delivery_radius_km": 8},
    )

    response = await client.patch(
        "/api/delivery/location", json={"delivery_radius_km": 10}
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["latitude"], body["longitude"]) == (17.4239, 78.4738)
    assert body["delivery_radius_km"] == 10


async def test_a_latitude_with_no_longitude_is_refused(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.patch(
        "/api/delivery/location", json={"latitude": 17.4239}
    )

    assert response.status_code == 400


async def test_another_restaurants_location_cannot_be_moved(
    client, db, restaurant, make_user, sign_in
):
    """The tenancy test — same shape as the Pidge one above."""
    await _owner(client, make_user, restaurant, sign_in)
    await client.patch(
        "/api/delivery/location",
        json={"latitude": 17.4239, "longitude": 78.4738},
    )

    stranger = Restaurant(slug="stranger2", name="Stranger's Second Kitchen")
    db.add(stranger)
    await db.commit()
    await db.refresh(stranger)
    other_owner = await make_user(
        "Other Owner 2", role=UserRole.owner, restaurant=stranger
    )
    sign_in(client, other_owner)

    response = await client.get("/api/delivery")

    assert response.status_code == 200
    assert response.json()["latitude"] is None, (
        "signing in as another restaurant must never see the first one's location"
    )


# The later tests reach for the account row directly; imported here rather
# than inside each one, as the file already does per-test above.
from sqlalchemy import select  # noqa: E402
from app.models.delivery import CourierAccount  # noqa: E402


# ------------------------------------- the address comes from the restaurant


async def test_coverage_is_built_from_the_restaurant_not_the_request(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """⚠️ ONE RECORD OF WHERE THE KITCHEN IS.

    The connect form used to ask for a centre, a radius and a city/state/
    pincode the settings page had already collected. Two records of one fact,
    and the address a rider was actually sent to was whichever got typed
    second. The request now carries a key and nothing else.
    """
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)

    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)
    assert response.status_code == 200, response.text

    account = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    assert account.coverage == {
        "latitude": 17.4126,
        "longitude": 78.4392,
        "radius_km": 8,
        "city": "Hyderabad",
        "state": "Telangana",
        "pincode": "500034",
    }


async def test_an_address_sent_with_the_key_is_ignored(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """A caller cannot smuggle a pickup point past the settings page."""
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)

    await client.put(
        "/api/delivery/partner",
        json={**CONNECT_BODY, "latitude": 1.0, "longitude": 2.0, "city": "Nowhere"},
    )

    account = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    assert account.coverage["latitude"] == 17.4126
    assert account.coverage["city"] == "Hyderabad"


async def test_connecting_without_an_address_is_refused(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """Failing at connect time is the only moment anybody is looking.

    A Pidge account with no pickup point cannot quote or book, so storing one
    would buy a row that looks connected and fails on the first real order.
    """
    await _owner(client, make_user, restaurant, sign_in)

    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert response.status_code == 400
    assert "Settings" in response.json()["detail"]
    assert (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none() is None


async def test_moving_the_restaurant_moves_where_riders_are_sent(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """⚠️ THE SNAPSHOT HAS TO FOLLOW, or a kitchen that moved keeps having
    riders sent to where it used to be.

    `Pidge` reads `CourierAccount.coverage`, so the account stores a copy. This
    is what keeps the copy true — the restaurant row stays the one record.
    """
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)
    await client.put("/api/delivery/partner", json=CONNECT_BODY)

    await client.patch(
        "/api/delivery/location",
        json={
            "latitude": 12.9716,
            "longitude": 77.5946,
            "pickup_address": "MG Road, Bengaluru",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560001",
        },
    )

    account = (
        await db.execute(
            select(CourierAccount)
            .where(CourierAccount.restaurant_id == restaurant.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert account.coverage["city"] == "Bengaluru"
    assert account.coverage["latitude"] == 12.9716
    assert account.coverage["pincode"] == "560001"


async def test_the_console_reads_the_address_back(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """Coordinates cannot be checked by eye; an address can."""
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)

    body = (await client.get("/api/delivery")).json()

    assert body["pickup_address"] == "Road No 12, Banjara Hills, Hyderabad"
    assert body["city"] == "Hyderabad"
    assert body["postal_code"] == "500034"


async def test_a_refused_connect_is_logged_with_pidges_own_reason(
    client, db, restaurant, make_user, sign_in, pidge_http, caplog
):
    """⚠️ THIS USED TO FAIL INVISIBLY, WHICH IS WHY THE TEST EXISTS.

    The 400 carries Pidge's words to whoever is at the form, and `from None`
    then dropped the chain — so a rejected connect left NO trace on the server.
    Answering "why did Pidge refuse?" an hour later meant asking the operator
    what they remembered seeing.

    Pidge distinguishes "username does not exist" from a wrong password, and
    those need different answers: one is the wrong KIND of credential, the
    other a typo. So the reason is kept verbatim — and the secret is not
    logged beside it.
    """
    import logging

    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)
    pidge_http.fails_with(400, "username does not exist.")

    with caplog.at_level(logging.WARNING, logger="nokvo.api.courier"):
        response = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert response.status_code == 400
    assert "username does not exist" in response.text

    refusals = [
        r.getMessage() for r in caplog.records if "pidge refused" in r.getMessage()
    ]
    assert refusals, "a refused connect wrote nothing to the log"
    assert "username does not exist" in refusals[0]
    # ⚠️ THE REASON TRAVELS, THE CREDENTIAL DOES NOT.
    assert CONNECT_BODY["password"] not in refusals[0]


# --------------------------------------------- this restaurant's own callback
#
# ⚠️ ONE URL PER RESTAURANT, BECAUSE THERE IS ONE PIDGE ACCOUNT PER RESTAURANT.
# `DELIVERY_CALLBACK_TOKEN` is platform-wide — the right shape for Uber, which
# is our account registered once by us, and the wrong shape for a provider whose
# account belongs to the restaurant. The URL has to go into THEIR dashboard, so
# the secret in it must not be able to touch anybody else's deliveries.


async def _connected(client, db, restaurant, make_user, sign_in, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://dine.example")
    monkeypatch.setattr(settings, "delivery_callback_token", "PLATFORM-SECRET")
    await _owner(client, make_user, restaurant, sign_in)
    await _located(db, restaurant)
    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)
    assert response.status_code == 200
    return response.json()


async def test_connecting_mints_this_restaurants_own_callback_url(
    client, db, restaurant, make_user, sign_in, pidge_http, monkeypatch
):
    body = await _connected(client, db, restaurant, make_user, sign_in, monkeypatch)

    url = body["partner"]["callback_url"]
    assert url.startswith("https://dine.example/api/webhooks/delivery/pidge/")
    # ⚠️ AND IT IS NOT THE PLATFORM SECRET. A restaurant holding that could push
    # a status onto any other restaurant's delivery.
    assert "PLATFORM-SECRET" not in url


async def test_reconnecting_does_not_invalidate_a_registered_url(
    client, db, restaurant, make_user, sign_in, pidge_http, monkeypatch
):
    """⚠️ A RECONNECT IS USUALLY SOMEBODY RETYPING A PASSWORD. Rotating the
    token there would silently break a URL they registered with Pidge weeks
    ago, and updates would stop with nothing on either side saying why."""
    first = await _connected(client, db, restaurant, make_user, sign_in, monkeypatch)

    again = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert again.status_code == 200
    assert again.json()["partner"]["callback_url"] == first["partner"]["callback_url"]


async def test_replacing_the_url_is_an_explicit_act(
    client, db, restaurant, make_user, sign_in, pidge_http, monkeypatch
):
    """The revoke button. The old URL dies immediately, which is the point."""
    first = await _connected(client, db, restaurant, make_user, sign_in, monkeypatch)

    replaced = await client.post("/api/delivery/partner/callback")

    assert replaced.status_code == 200
    new_url = replaced.json()["partner"]["callback_url"]
    assert new_url != first["partner"]["callback_url"]
    assert new_url.startswith("https://dine.example/api/webhooks/delivery/pidge/")


async def test_replacing_without_an_account_is_a_404(
    client, db, restaurant, make_user, sign_in
):
    await _owner(client, make_user, restaurant, sign_in)

    assert (await client.post("/api/delivery/partner/callback")).status_code == 404


async def test_no_public_base_url_means_no_half_built_address(
    client, db, restaurant, make_user, sign_in, pidge_http, monkeypatch
):
    """⚠️ NOTHING IS BETTER THAN A URL THAT 404s INSIDE SOMEBODY ELSE'S
    DASHBOARD. The console renders the generate action instead."""
    await _connected(client, db, restaurant, make_user, sign_in, monkeypatch)
    monkeypatch.setattr(settings, "public_base_url", "")

    body = (await client.get("/api/delivery")).json()

    assert body["partner"]["callback_url"] is None
