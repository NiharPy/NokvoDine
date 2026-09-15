"""Attaching a restaurant's own Pidge account from the STAFF console.

⚠️ THIS ROUTE EXISTS BECAUSE THE OWNER'S ONE CANNOT SERVE A REP.
`PUT /api/delivery/partner` resolves its tenant through `RestaurantId`, which
reads `user.restaurant_id` — and a NOKVO staff account has none. So the person
who has just onboarded a restaurant, standing in it, holding the owner's Pidge
login, would get a 409 from the single endpoint that could finish the job. The
same reason `app/api/places.py`'s docstring gives for refusing that dependency.

The two routes share `courier.connect_pidge`, so §73.4's rule — the credential
is PROVEN against Pidge before anything is written — cannot drift between them.
That is what the last test here pins.
"""

from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from httpx import ASGITransport, AsyncClient

from app.core.db import get_session
from app.models import UserRole
from app.models.delivery import CourierAccount

pytestmark = pytest.mark.asyncio

CONNECT_BODY = {
    "username": "nokvo-dine",
    "password": "pk_live_test_9c1a4f2a",
    "latitude": 17.4126,
    "longitude": 78.4392,
    "radius_km": 8,
    "city": "Hyderabad",
    "state": "Telangana",
    "pincode": "500034",
}


@pytest_asyncio.fixture
async def app(db):
    from fastapi import FastAPI

    from app.api.admin import router as admin_router
    from app.api.auth import router as auth_router
    from app.api.courier import router as courier_router

    application = FastAPI()
    application.include_router(auth_router)
    application.include_router(admin_router)
    application.include_router(courier_router)
    application.dependency_overrides[get_session] = lambda: db
    return application


@pytest_asyncio.fixture
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t"
    ) as c:
        yield c


@pytest.fixture
def pidge_http(monkeypatch):
    """Pidge's login, faked — the fixture `tests/api/test_delivery_settings.py`
    already uses, duplicated because pytest does not share fixtures across
    sibling files.

    ⚠️ PATCHES THE CLASS WITH A `MockTransport` FACTORY, NOT `AsyncClient.send`.
    Patching `send` intercepts the TEST CLIENT's own requests to the app as
    well, so sign-in itself starts receiving Pidge's login payload and every
    assertion in the file becomes a 401 about nothing.
    """

    class Recorder:
        def __init__(self) -> None:
            self.requests: list[httpx.Request] = []
            self.handler = lambda request: httpx.Response(
                200, json={"data": {"token": "Bearer test-token"}}
            )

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


def _url(restaurant_id: int) -> str:
    return f"/api/admin/restaurants/{restaurant_id}/delivery/partner"


async def test_a_rep_can_connect_for_a_restaurant_they_do_not_belong_to(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """⚠️ THE WHOLE POINT. The staff account has `restaurant_id = None`, which is
    exactly what makes the owner's route unusable to it."""
    staff = await make_user("rep", role=UserRole.superadmin)
    assert staff.restaurant_id is None
    sign_in(client, staff)
    # Coverage comes off the restaurant now, so a rep connecting for one needs
    # it to have an address — the same precondition the owner's route has, and
    # for the same reason: a Pidge account with no pickup point cannot book.
    restaurant.latitude = 17.4126
    restaurant.longitude = 78.4392
    restaurant.city = "Hyderabad"
    restaurant.state = "Telangana"
    restaurant.postal_code = "500034"
    await db.commit()

    response = await client.put(_url(restaurant.id), json=CONNECT_BODY)

    assert response.status_code == 200, response.text
    account = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    assert account.verified_at is not None


async def test_the_owners_route_still_refuses_a_rep(
    client, restaurant, make_user, sign_in, pidge_http
):
    """The 409 this route was added to route around. If this ever starts
    passing, the admin route has stopped being necessary — and something has
    quietly widened tenant scoping."""
    sign_in(client, await make_user("rep", role=UserRole.superadmin))

    response = await client.put("/api/delivery/partner", json=CONNECT_BODY)

    assert response.status_code == 409


async def test_the_password_never_comes_back(
    client, restaurant, make_user, sign_in, pidge_http
):
    """§73.4: write-only, and nothing this module returns contains it."""
    sign_in(client, await make_user("rep", role=UserRole.superadmin))

    response = await client.put(_url(restaurant.id), json=CONNECT_BODY)

    assert CONNECT_BODY["password"] not in response.text


async def test_a_credential_pidge_rejects_stores_nothing(
    client, db, restaurant, make_user, sign_in, pidge_http
):
    """⚠️ THE PROBE-BEFORE-WRITE RULE, PINNED ON THE SHARED FUNCTION.

    A typo must be a 400 with nothing stored, never a connected-looking row that
    quietly never books. Both routes go through `connect_pidge`, so asserting it
    here asserts it for the owner's route too.
    """
    sign_in(client, await make_user("rep", role=UserRole.superadmin))
    pidge_http.fails_with(401, "invalid credentials")

    response = await client.put(_url(restaurant.id), json=CONNECT_BODY)

    assert response.status_code == 400
    assert (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant.id
            )
        )
    ).scalars().all() == []


async def test_a_non_superadmin_is_refused(
    client, restaurant, make_user, sign_in, pidge_http
):
    """It writes a credential for a tenant the caller does not belong to, so it
    is the top tier or nothing."""
    sign_in(
        client,
        await make_user("owner", role=UserRole.owner, restaurant=restaurant),
    )

    response = await client.put(_url(restaurant.id), json=CONNECT_BODY)

    assert response.status_code in (401, 403)
