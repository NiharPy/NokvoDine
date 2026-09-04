"""`/api/places/*` over HTTP — the console's window onto Google, proxied.

Same shape `tests/api/test_delivery_settings.py` uses: a real session cookie
via `sign_in`, never `dependency_overrides` on the thing under test. Google's
own HTTP is faked by monkeypatching `Places._call` at the class level — the
router builds its own module-level `Places()` instance
(`app/api/places.py:_places`), so there is no per-instance hook for a test to
reach, the same reason `tests/cart/test_order_flow.py` patches the class
rather than an instance.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.chat.places import Places
from app.core.config import settings
from app.core.db import get_session
from app.models import UserRole


@pytest_asyncio.fixture
async def app(db):
    """Only what this file needs: sign-in, and the router under test."""
    from fastapi import FastAPI

    from app.api.auth import router as auth_router
    from app.api.places import router as places_router

    application = FastAPI()
    application.include_router(auth_router)
    application.include_router(places_router)
    application.dependency_overrides[get_session] = lambda: db
    return application


@pytest_asyncio.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


def _fake_call(monkeypatch, *, autocomplete=None, details=None):
    from app.chat.places import AUTOCOMPLETE_URL

    async def fake(self, method, url, *, json=None, params=None, fields=None):
        return autocomplete if url == AUTOCOMPLETE_URL else details

    monkeypatch.setattr(Places, "_call", fake)


async def test_autocomplete_requires_authentication(client):
    resp = await client.get(
        "/api/places/autocomplete", params={"input": "Sai Residency", "session_token": "t"}
    )
    assert resp.status_code == 401


async def test_details_requires_authentication(client):
    resp = await client.get(
        "/api/places/details", params={"place_id": "ChIJ_test", "session_token": "t"}
    )
    assert resp.status_code == 401


async def test_an_unconfigured_key_says_unavailable_rather_than_empty(
    client, sign_in, make_user, monkeypatch
):
    """⚠️ NOT A 500, AND NOT A SHRUG EITHER.

    ⚠️ THE KEY IS BLANKED EXPLICITLY, NOT ASSUMED ABSENT. This test used to say
    "the key is unset in the test environment by default" and rely on it — but
    `Settings` loads `backend/.env`, so on any developer machine with a real key
    this test reached out to GOOGLE, over the network, on a BILLABLE API. It
    passed anyway for the whole of its life because that key was being refused
    (the project's billing was closed), so a live 403 and a missing key produce
    the same answer. The moment billing was fixed it started returning real
    Bombay addresses and failing. A test that only passes while a paid
    dependency is broken is not testing what it claims to.

    This used to answer
    `{"suggestions": []}` — the same body Google returns when it has looked and
    found nothing — so the console drew an empty dropdown, which draws nothing
    at all. A staff member typing into an apparently plain text box could not
    tell "no such place" from "this feature is not switched on".
    """
    monkeypatch.setattr(settings, "google_places_api_key", "")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/autocomplete",
        params={"input": "Sai Residency", "session_token": "tok"},
    )

    assert resp.status_code == 200
    assert resp.json() == {"suggestions": [], "available": False}


async def test_a_refused_key_says_unavailable(
    client, sign_in, make_user, monkeypatch
):
    """The case that actually happened: the key is set, and Google answers 403
    PERMISSION_DENIED — restricted to the wrong IP, or the wrong API enabled.

    `Places._request` collapses that to `None` so a DINER's order never dies
    over it, which is right. The console must not inherit that silence.
    """
    async def _refused(*args, **kwargs):
        return None  # what `_request` returns for every Google failure

    monkeypatch.setattr(Places, "_call", _refused, raising=False)
    monkeypatch.setattr(Places, "_post", _refused, raising=False)
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/autocomplete",
        params={"input": "Sai Residency", "session_token": "tok"},
    )

    assert resp.status_code == 200
    assert resp.json() == {"suggestions": [], "available": False}


async def test_google_knowing_no_such_place_is_available_and_empty(
    client, sign_in, make_user, monkeypatch
):
    """⚠️ THE OTHER HALF OF THE PAIR. An empty list with `available: true` is a
    real answer — Google looked, and there is no such place. It must stay
    distinguishable from the two refusals above, or the fix is only cosmetic."""
    _fake_call(monkeypatch, autocomplete={"suggestions": []})
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/autocomplete",
        params={"input": "Nowhere At All", "session_token": "tok"},
    )

    assert resp.status_code == 200
    assert resp.json() == {"suggestions": [], "available": True}


async def test_autocomplete_response_shape(client, sign_in, make_user, monkeypatch):
    _fake_call(
        monkeypatch,
        autocomplete={
            "suggestions": [
                {
                    "placePrediction": {
                        "placeId": "ChIJ_test",
                        "structuredFormat": {
                            "mainText": {"text": "Sai Residency"},
                            "secondaryText": {"text": "Banjara Hills"},
                        },
                    }
                }
            ]
        },
    )
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/autocomplete",
        params={"input": "Sai Residency", "session_token": "tok"},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "suggestions": [
            {"place_id": "ChIJ_test", "title": "Sai Residency", "subtitle": "Banjara Hills"}
        ],
        "available": True,
    }


async def test_details_response_shape(client, sign_in, make_user, monkeypatch):
    _fake_call(
        monkeypatch,
        details={
            "id": "ChIJ_test",
            "formattedAddress": "Sai Residency, Banjara Hills, Hyderabad",
            "location": {"latitude": 17.4239, "longitude": 78.4738},
            "addressComponents": [
                {"longText": "500034", "shortText": "500034", "types": ["postal_code"]},
            ],
        },
    )
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/details", params={"place_id": "ChIJ_test", "session_token": "tok"}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["latitude"] == 17.4239
    assert body["longitude"] == 78.4738
    assert body["pincode"] == "500034"


async def test_details_that_google_cannot_resolve_is_a_404_not_a_500(
    client, sign_in, make_user, monkeypatch
):
    _fake_call(monkeypatch, details=None)
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    resp = await client.get(
        "/api/places/details", params={"place_id": "ChIJ_ghost", "session_token": "tok"}
    )

    assert resp.status_code == 404


async def test_the_session_token_sent_is_the_one_forwarded(
    client, sign_in, make_user, monkeypatch
):
    """No token is minted here — the caller's own token, whatever it sent,
    is what reaches Google, so the console's own billing-session discipline
    (one token per search, closed by the details call) is preserved end to
    end rather than silently replaced by a new one at this hop."""
    captured: dict = {}

    async def fake(self, method, url, *, json=None, params=None, fields=None):
        captured["json"] = json
        captured["params"] = params
        return {"suggestions": []}

    monkeypatch.setattr(Places, "_call", fake)
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)

    await client.get(
        "/api/places/autocomplete",
        params={"input": "Sai Residency", "session_token": "caller-minted-token"},
    )

    assert captured["json"]["sessionToken"] == "caller-minted-token"
