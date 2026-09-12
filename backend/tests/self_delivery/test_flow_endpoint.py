"""The data-exchange endpoint: the encryption, and the four things it answers.

⚠️ THIS IS THE STACK §44 DECLINED, AND IT IS HERE FOR ONE FLOW ONLY. The cart
and the customize flow are still static and should stay that way — their data
is fresh the moment the message leaves. An order moves for forty minutes after
the tracker is sent, which is why four separate status messages existed and why
they could stop once this surface became live.

THE THREE MISTAKES THIS FILE EXISTS TO CATCH, all of which "work" in the sense
of producing a well-formed response that the client silently cannot open:

  * encrypting the reply under the request's own IV instead of the flipped one;
  * returning JSON instead of a raw base64 string;
  * answering `ping` cheerfully on a deployment that cannot decrypt anything.
"""

from __future__ import annotations

import base64
import json
import os

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from httpx import ASGITransport, AsyncClient

from app.chat import flow_crypto
from app.core.config import settings
from app.core.db import get_session

TOKEN = "flow-path-token-for-tests"


@pytest.fixture(scope="module")
def keys():
    return flow_crypto.generate_keys()


@pytest.fixture(autouse=True)
def _crypto_key(monkeypatch):
    """The Fernet key that opens `credentials_encrypted`, where the flow key lives."""
    from app.core import crypto

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


@pytest_asyncio.fixture(autouse=True)
async def account(db, restaurant, keys, _crypto_key):
    """⚠️ THE KEY IS THE TENANT'S NOW, NOT THE PROCESS'S.

    This fixture used to be three `monkeypatch.setattr` calls on `settings`,
    which is exactly the shape of the bug: one key for one deployment, when
    Meta registers a key per PHONE NUMBER and this platform has one per
    restaurant. The endpoint resolves the account from the path token and opens
    the request with that account's own key.
    """
    from app.core import crypto
    from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

    private, _ = keys
    row = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live,
        phone_number_id="1272600789272160",
        waba_id="4399441257052944",
        flow_endpoint_token=TOKEN,
        credentials_encrypted=crypto.encrypt_json(
            {"access_token": "tenant-token", "flow_private_key": private}
        ),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _request(payload: dict, keys, *, aes: bytes | None = None, iv: bytes | None = None):
    """Build a request exactly as Meta does, and keep the key to open the reply."""
    _, public = keys
    aes = aes or os.urandom(32)
    iv = iv or os.urandom(16)
    pub = serialization.load_pem_public_key(public.encode())
    body = {
        "encrypted_aes_key": base64.b64encode(
            pub.encrypt(
                aes,
                padding.OAEP(
                    mgf=padding.MGF1(hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
        ).decode(),
        "encrypted_flow_data": base64.b64encode(
            AESGCM(aes).encrypt(iv, json.dumps(payload).encode(), None)
        ).decode(),
        "initial_vector": base64.b64encode(iv).decode(),
    }
    return body, aes, iv


def _open(response_text: str, aes: bytes, iv: bytes) -> dict:
    """Decrypt a reply the way the client does — with the IV inverted."""
    flipped = bytes(byte ^ 0xFF for byte in iv)
    plain = AESGCM(aes).decrypt(flipped, base64.b64decode(response_text), None)
    return json.loads(plain)


@pytest_asyncio.fixture
async def client(db):
    from fastapi import FastAPI

    from app.api.flows import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


# ------------------------------------------------------------------ the crypto


def test_a_request_round_trips(keys):
    body, aes, iv = _request({"version": "3.0", "action": "ping"}, keys)

    decrypted = flow_crypto.decrypt(body, keys[0])

    assert decrypted.action == "ping"
    assert decrypted.aes_key == aes
    assert decrypted.iv == iv


def test_the_reply_is_sealed_under_a_flipped_iv(keys):
    """⚠️ THE MISTAKE THAT LOOKS LIKE IT WORKS. Encrypting under the request's
    own IV succeeds, produces a well-formed body, and leaves the client unable
    to open it — with no error anywhere on our side. A key must never encrypt
    twice under one nonce."""
    body, aes, iv = _request({"version": "3.0", "action": "ping"}, keys)
    decrypted = flow_crypto.decrypt(body, keys[0])

    sealed = flow_crypto.encrypt({"data": {"status": "active"}}, decrypted)

    assert _open(sealed, aes, iv) == {"data": {"status": "active"}}
    with pytest.raises(Exception):
        # The same bytes under the UNflipped IV must not open.
        AESGCM(aes).decrypt(iv, base64.b64decode(sealed), None)


def test_a_payload_shorter_than_its_tag_is_refused(keys):
    body, _, _ = _request({"action": "ping"}, keys)
    body["encrypted_flow_data"] = base64.b64encode(b"short").decode()

    with pytest.raises(flow_crypto.FlowCryptoError):
        flow_crypto.decrypt(body, keys[0])


def test_a_key_we_do_not_hold_is_refused(keys):
    """⚠️ NOW ALSO THE CROSS-TENANT CASE. Two restaurants hold two keys, and
    one must never open the other's request — which before this change was not
    a case that could exist, because there was one key for everybody."""
    other_private, _ = flow_crypto.generate_keys()
    body, _, _ = _request({"action": "ping"}, keys)

    with pytest.raises(flow_crypto.FlowCryptoError):
        flow_crypto.decrypt(body, other_private)


def test_an_absent_key_refuses_rather_than_degrading(keys):
    body, _, _ = _request({"action": "ping"}, keys)

    with pytest.raises(flow_crypto.NotConfigured):
        flow_crypto.decrypt(body, "")


# ------------------------------------------------------------------ the route


async def test_the_health_check_answers_active(client, keys):
    body, aes, iv = _request({"version": "3.0", "action": "ping"}, keys)

    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert response.status_code == 200
    # ⚠️ A RAW BASE64 STRING WITH text/plain. JSON would be a quoted string,
    # which is a different body, and the client rejects it naming nothing.
    assert response.headers["content-type"].startswith("text/plain")
    assert _open(response.text, aes, iv) == {"data": {"status": "active"}}


async def test_a_tenant_without_a_key_fails_its_health_check(
    client, keys, account, db
):
    """⚠️ A CHEERFUL PING FROM A DEPLOYMENT THAT CANNOT DECRYPT ANYTHING tells
    Meta the endpoint is live and lets a flow be published against it."""
    from app.core import crypto

    body, _, _ = _request({"action": "ping"}, keys)
    # The tenant exists and its endpoint token resolves — it simply has no key,
    # which is the exact state every production account was in.
    account.credentials_encrypted = crypto.encrypt_json({"access_token": "t"})
    await db.commit()

    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert response.status_code == 500


async def test_a_bad_path_token_is_refused(client, keys):
    body, _, _ = _request({"action": "ping"}, keys)

    response = await client.post("/api/webhooks/flows/not-the-token", json=body)

    assert response.status_code == 403


async def test_an_undecryptable_request_asks_meta_to_refresh_the_key(
    client, keys, account, db
):
    """⚠️ 421 IS META'S OWN "YOUR PUBLIC KEY IS STALE" SIGNAL — the client
    re-fetches and retries, which is exactly the recovery a half-finished
    rotation needs. Any other code makes it give up.

    Now driven by the ACCOUNT holding a different key than the one Meta
    encrypted with — which is what a re-registered number actually produces,
    and the state that reads as `MISMATCH` on the number.
    """
    from app.core import crypto

    body, _, _ = _request({"action": "ping"}, keys)
    other_private, _ = flow_crypto.generate_keys()
    account.credentials_encrypted = crypto.encrypt_json(
        {"access_token": "t", "flow_private_key": other_private}
    )
    await db.commit()

    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert response.status_code == 421


async def test_a_client_error_is_acknowledged_rather_than_answered(client, keys):
    """⚠️ THE CLIENT TELLING US IT COULD NOT RENDER WHAT WE SENT. Replying with
    a screen it has already refused loops; acknowledging ends it."""
    body, aes, iv = _request(
        {
            "version": "3.0",
            "action": "data_exchange",
            "screen": "TRACK",
            "data": {"error_message": "could not render"},
        },
        keys,
    )

    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert _open(response.text, aes, iv) == {"data": {"acknowledged": True}}


async def test_opening_it_returns_the_order_as_it_stands(
    client, keys, db, restaurant, make_order
):
    from app.models.order import OrderStatus
    from app.orders.service import OrderService
    from app.self_delivery import tracking

    order = await make_order(status=OrderStatus.preparing)
    token = tracking.mint_link(order)
    await db.commit()
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.out_for_delivery
    )

    body, aes, iv = _request(
        {"version": "3.0", "action": "INIT", "flow_token": token}, keys
    )
    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    answer = _open(response.text, aes, iv)
    assert answer["screen"] == "TRACK"
    assert "out for delivery" in answer["data"]["status"]
    assert order.code in answer["data"]["heading"]


async def test_a_dead_checkout_token_is_not_answered_with_the_tracker(
    client, keys
):
    """⚠️ THE SILENT WRONG ANSWER §120 LOOKED STRAIGHT PAST.

    A token matching no live checkout session used to fall through to the
    TRACKER, which answers an unresolvable token with its own friendly
    `{"screen": "TRACK"}` fallback. For a CHECKOUT message that is a screen the
    flow does not declare, so Meta refuses it and the diner sees "Something
    went wrong" — while our side logged nothing at all, because no handler
    raised.

    And it is the ordinary state of every checkout message but the newest:
    `flow_v2_token` is one column, overwritten on each send and cleared on
    submit and on an idle reset.

    A dead end is still a dead end — there is no screen we could honestly name
    for a token we cannot place — but it must be an ERROR rather than a screen
    from the wrong flow, so it is logged and findable.
    """
    body, _aes, _iv = _request(
        {
            "version": "3.0",
            "action": "INIT",
            "flow_token": "a-token-that-matches-nothing",
        },
        keys,
    )

    response = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert response.status_code == 500


async def test_working_a_form_counts_as_the_diner_speaking(
    client, keys, db, restaurant, account
):
    """⚠️ FILLING IN A FLOW USED TO COUNT AS SILENCE.

    Opening a Flow and moving between its screens sends nothing to the
    messages webhook — every tap arrives at THIS endpoint instead — so
    `last_diner_message_at` stood still for as long as somebody took over the
    form. Fifteen minutes of that and `idle.reset_if_idle` fires on their next
    message and drops the cart they were in the middle of ordering. Seen doing
    exactly that in production on 2026-09-12, thirteen seconds after the diner
    moved from CART to ADDRESS.

    `idle.still_working` already covers a completed submission arriving as an
    `nfm_reply`. This is the other half: they were inside our UI the whole
    time, so the silence was ours to expect.
    """
    from datetime import UTC, datetime, timedelta

    from app.chat import order_flow_v3 as v3
    from app.chat.navigation import _put_slot, _session

    stale = datetime.now(UTC) - timedelta(hours=2)
    session = await _session(db, restaurant.id, "919876543210")
    session.flow_v2_token = "a-live-checkout-token"
    session.last_diner_message_at = stale
    _put_slot(session, v3.SLOT, {"screen": v3.CART, "slots": {}})
    await db.commit()

    body, _aes, _iv = _request(
        {
            "version": "3.0",
            "action": "INIT",
            "flow_token": "a-live-checkout-token",
        },
        keys,
    )
    await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    await db.refresh(session)
    # `as_utc` because SQLite hands back a naive datetime — the same helper
    # `idle.last_spoke` uses on this exact column, for this exact reason.
    from app.core.db import as_utc

    assert as_utc(session.last_diner_message_at) > stale


# --------------------------------------------------------------- the tenancy


async def test_another_tenants_flow_token_is_refused(
    client, keys, account, db, restaurant, make_order
):
    """⚠️ THE LEAK THE PER-TENANT ENDPOINT MAKES POSSIBLE, AND MUST NOT ALLOW.

    Every restaurant now has its own endpoint URL. A `flow_token` minted for
    one restaurant's order, replayed against another's endpoint, would
    otherwise be resolved and answered — reading one tenant's order status out
    of another tenant's URL. `app/channels/routing.py` calls a cross-tenant
    leak "the failure that ends a Tech Provider relationship"; this is the same
    boundary on the flows path.

    Note the request is perfectly well-formed and decrypts cleanly. Only the
    ownership check stands between it and an answer.
    """
    from app.core import crypto
    from app.models.restaurant import Restaurant
    from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount
    from app.self_delivery import tracking

    order = await make_order()
    token = tracking.mint_link(order)
    await db.commit()

    # A second restaurant, with its own endpoint and its own key.
    rival = Restaurant(slug="rival", name="Rival Dosa")
    db.add(rival)
    await db.flush()
    private, _ = flow_crypto.generate_keys()
    db.add(
        WhatsAppAccount(
            restaurant_id=rival.id,
            provider=ChannelProvider.meta_cloud,
            status=ConnectionStatus.live,
            phone_number_id="999",
            waba_id="888",
            flow_endpoint_token="rival-endpoint-token",
            credentials_encrypted=crypto.encrypt_json(
                {"access_token": "t", "flow_private_key": private}
            ),
        )
    )
    await db.commit()

    # Encrypted under the RIVAL's own public key, so decryption succeeds and
    # only the ownership check can refuse it.
    body, _, _ = _request(
        {"version": "3.0", "action": "data_exchange", "flow_token": token},
        (private, _public_of(private)),
    )

    response = await client.post(
        "/api/webhooks/flows/rival-endpoint-token", json=body
    )

    assert response.status_code == 403

    # ⚠️ THE CONTROL. The identical request on the token's OWN endpoint is
    # answered — otherwise the 403 above could be any of a dozen things and
    # this test would pass while proving nothing.
    body, aes, iv = _request(
        {"version": "3.0", "action": "data_exchange", "flow_token": token}, keys
    )
    ok = await client.post(f"/api/webhooks/flows/{TOKEN}", json=body)

    assert ok.status_code == 200
    assert "screen" in _open(ok.text, aes, iv)


def _public_of(private_pem: str) -> str:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(private_pem.encode(), password=None)
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
