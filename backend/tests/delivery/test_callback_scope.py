"""Which restaurant a courier callback is allowed to touch.

⚠️ **THE ASSUMPTION THAT BROKE.** `app/api/delivery.py`'s docstring justifies a
single platform-wide URL: *"Uber registers a single callback per app and knows
nothing about our tenants, so the payload's own `delivery_id` is the only way
back to a restaurant."* That is sound — for Uber, where the account is OURS and
there is one of it, so its ids are globally unique.

Every restaurant holds its OWN Pidge account. A provider's ids need only be
unique within an account, so two restaurants can hold the same one, and the
lookup's `.first()` would have written a status, a rider's name and a tracking
URL onto whichever row came back — another restaurant's order. And the URL has
to go INTO the restaurant's own Pidge account, which meant handing a tenant the
platform secret: a key to every other tenant's deliveries.

So: a token per account, which both scopes the lookup and keeps the blast
radius to one restaurant. And ambiguity is refused rather than guessed, which is
the part that is right whatever Pidge answers about per-account URLs.
"""

from __future__ import annotations

import logging

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import delivery as delivery_api
from app.core.config import settings
from app.core.db import get_session
from app.models.delivery import (
    CourierAccount,
    CourierProvider,
    DeliveryStatus,
)

PLATFORM = "platform-tok"
ACCOUNT_TOKEN = "account-tok-restaurant-one"


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setattr(settings, "delivery_callback_token", PLATFORM)
    api = FastAPI()
    api.include_router(delivery_api.router)
    api.dependency_overrides[get_session] = lambda: db
    return AsyncClient(transport=ASGITransport(app=api), base_url="http://test")


@pytest.fixture
def captured(monkeypatch):
    calls: list[tuple] = []

    async def _fake(provider, payload, restaurant_id=None):
        calls.append((provider, payload, restaurant_id))

    monkeypatch.setattr(delivery_api, "handle_callback", _fake)
    return calls


@pytest.fixture
def sessioned(monkeypatch, sessions):
    monkeypatch.setattr(delivery_api, "SessionLocal", sessions)


@pytest_asyncio.fixture
async def account(db, restaurant):
    row = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.pidge,
        enabled=True,
        callback_token=ACCOUNT_TOKEN,
    )
    db.add(row)
    await db.commit()
    return row


def _order_object(pidge_id="SHARED-1", status="rider_assigned"):
    return {"data": {"id": pidge_id, "trips": [{"status": status}]}}


# ------------------------------------------------------------ the token


async def test_an_accounts_own_token_names_its_restaurant(
    client, captured, account, restaurant
):
    """⚠️ THE TENANT COMES FROM THE URL, NEVER THE BODY. A courier still cannot
    name a restaurant — the token names the account."""
    async with client as http:
        answer = await http.post(
            f"/api/webhooks/delivery/pidge/{ACCOUNT_TOKEN}", json=_order_object()
        )

    assert answer.status_code == 200
    assert captured[0][2] == restaurant.id


async def test_the_platform_token_names_no_restaurant(client, captured, account):
    """Uber's shape, unchanged: one callback for the whole app, and the
    payload's own id is the only route back."""
    async with client as http:
        answer = await http.post(
            f"/api/webhooks/delivery/pidge/{PLATFORM}", json=_order_object()
        )

    assert answer.status_code == 200
    assert captured[0][2] is None


async def test_a_token_does_not_cross_providers(client, captured, account):
    """⚠️ A PIDGE ACCOUNT'S SECRET IS NOT A SHADOWFAX CREDENTIAL. The lookup is
    scoped by provider, so the same string on another provider's path is simply
    an unknown token."""
    async with client as http:
        answer = await http.post(
            f"/api/webhooks/delivery/shadowfax/{ACCOUNT_TOKEN}", json={}
        )

    assert answer.status_code == 403
    assert captured == []


async def test_an_unknown_token_is_refused(client, captured, account):
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge/not-a-token-anyone-minted",
            json=_order_object(),
        )

    assert answer.status_code == 403
    assert captured == []


async def test_an_account_with_no_token_cannot_be_reached(db, restaurant):
    """⚠️ NULL IS NOT A TOKEN. Every account connected before this existed
    carries one, and a query that matched them would authenticate all of them
    at once."""
    db.add(CourierAccount(
        restaurant_id=restaurant.id, provider=CourierProvider.pidge,
        enabled=True, callback_token=None,
    ))
    await db.commit()

    assert await delivery_api._account_for_token(
        db, CourierProvider.pidge, ""
    ) is None


# ------------------------------------------------------------ the lookup


async def test_the_same_external_id_in_two_restaurants_does_not_cross(
    db, sessioned, restaurant, other_restaurant, order, delivery
):
    """⚠️ THE CROSS-TENANT WRITE THIS EXISTS TO STOP. Pidge numbers orders per
    account, so two restaurants holding `SHARED-1` is not a freak collision —
    it is the expected consequence of an account each."""
    mine = await delivery(
        await order(restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )
    theirs = await delivery(
        await order(other_restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )

    await delivery_api.handle_callback(
        CourierProvider.pidge, _order_object(), restaurant.id
    )

    await db.refresh(mine)
    await db.refresh(theirs)
    assert mine.status is DeliveryStatus.assigned
    assert theirs.status is DeliveryStatus.booked, "another tenant's row moved"


async def test_an_ambiguous_callback_is_refused_rather_than_guessed(
    db, sessioned, restaurant, other_restaurant, order, delivery, caplog
):
    """⚠️ DROPPING AN UPDATE IS RECOVERABLE — the poll still runs. Writing it to
    the wrong restaurant is not, so an unscoped callback that matches two rows
    moves neither."""
    mine = await delivery(
        await order(restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )
    theirs = await delivery(
        await order(other_restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )

    with caplog.at_level(logging.ERROR, logger="nokvo.api.delivery"):
        await delivery_api.handle_callback(CourierProvider.pidge, _order_object())

    await db.refresh(mine)
    await db.refresh(theirs)
    assert mine.status is DeliveryStatus.booked
    assert theirs.status is DeliveryStatus.booked
    assert "ambiguous" in caplog.text
    # The log says what to do about it, not just that it happened.
    assert "callback URL" in caplog.text


async def test_one_row_is_still_applied_when_nothing_is_ambiguous(
    db, sessioned, restaurant, order, delivery
):
    """The hardening must not cost the ordinary case."""
    row = await delivery(
        await order(restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )

    await delivery_api.handle_callback(CourierProvider.pidge, _order_object())

    await db.refresh(row)
    assert row.status is DeliveryStatus.assigned


async def test_a_scoped_callback_for_another_restaurant_matches_nothing(
    db, sessioned, restaurant, other_restaurant, order, delivery
):
    """A token belonging to one account cannot reach a delivery that is not
    that account's, even when the id is right."""
    row = await delivery(
        await order(restaurant), status=DeliveryStatus.booked,
        provider=CourierProvider.pidge, external_id="SHARED-1",
    )

    await delivery_api.handle_callback(
        CourierProvider.pidge, _order_object(), other_restaurant.id
    )

    await db.refresh(row)
    assert row.status is DeliveryStatus.booked


# ------------------------------------------- the secret in a header, not a URL
#
# ⚠️ **THE PROVIDER'S FORM DECIDES THE SHAPE.** Pidge asks for a webhook URL and
# an auth token as two separate fields, so an operator pastes the clean URL —
# and a route that only matches with a token segment answers 404 to every
# callback while the integration looks configured on their side. Measured in
# production: `POST /api/webhooks/delivery/pidge/` returned 404.
#
# It is also the better place for a secret. A token in a path reaches access
# logs, proxy logs and error reports, and cannot be redacted afterwards.


async def test_the_clean_url_works_with_the_token_in_a_header(
    client, captured, account, restaurant
):
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge",
            json=_order_object(),
            headers={"X-Auth-Token": ACCOUNT_TOKEN},
        )

    assert answer.status_code == 200
    assert captured[0][2] == restaurant.id


async def test_the_trailing_slash_form_works_too(client, captured, account):
    """What a dashboard field actually contains, trailing slash and all."""
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge/",
            json=_order_object(),
            headers={"Authorization": PLATFORM},
        )

    assert answer.status_code == 200
    assert captured[0][2] is None


async def test_a_bearer_prefix_is_stripped(client, captured, account, restaurant):
    """⚠️ PIDGE'S OWN LOGIN TOKEN ALREADY CARRIES "Bearer " — see `pidge.py`'s
    first trap — so a provider echoing one back is entirely plausible."""
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge",
            json=_order_object(),
            headers={"Authorization": f"Bearer {ACCOUNT_TOKEN}"},
        )

    assert answer.status_code == 200
    assert captured[0][2] == restaurant.id


async def test_the_token_in_the_path_still_works(client, captured, account, restaurant):
    """Uber and Shadowfax are registered that way already, and a working
    integration is not worth breaking for tidiness."""
    async with client as http:
        answer = await http.post(
            f"/api/webhooks/delivery/pidge/{ACCOUNT_TOKEN}", json=_order_object()
        )

    assert answer.status_code == 200
    assert captured[0][2] == restaurant.id


async def test_a_header_token_nobody_minted_is_refused(client, captured, account):
    """The token Pidge's dashboard generates is not ours. Same length, same
    alphabet, and authentication is by VALUE — so it does not get in."""
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge",
            json=_order_object(),
            headers={"X-Auth-Token": "ihwrPt9o_JVkPkaGrrMEZH3rlZ5KsLEC0W9vIxRxVSA"},
        )

    assert answer.status_code == 403
    assert captured == []


async def test_nothing_at_all_is_refused(client, captured, account):
    async with client as http:
        answer = await http.post(
            "/api/webhooks/delivery/pidge", json=_order_object()
        )

    assert answer.status_code == 403
    assert captured == []


async def test_the_refusal_names_the_fields_it_tried_not_their_contents(
    client, captured, account, caplog
):
    """⚠️ THE DIAGNOSTIC IS "WHICH FIELDS DID IT TRY", and the values are exactly
    what must not be logged — this request failed BECAUSE one of them was a live
    secret that did not match."""
    secret = "not-the-right-token-but-still-a-secret"
    with caplog.at_level(logging.WARNING, logger="nokvo.api.delivery"):
        async with client as http:
            await http.post(
                "/api/webhooks/delivery/pidge",
                json=_order_object(),
                headers={"X-Auth-Token": secret},
            )

    assert "x-auth-token" in caplog.text
    assert secret not in caplog.text
