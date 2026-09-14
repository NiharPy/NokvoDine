"""The inbound routes.

Authentication first, because these are the only endpoints in the application
that a stranger on the internet can reach and that mutate carts. Then the
shared handler, whose job is to prove that a Gupshup delivery and a Meta
delivery are the same thing past the door.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.api import webhooks
from app.core.config import settings
from app.models.whatsapp import ChannelProvider

SECRET = "meta-app-secret"


def envelope(phone_number_id: str, text: str = "two chicken biryanis", wamid="wamid.A"):
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": phone_number_id},
                            "contacts": [
                                {"profile": {"name": "Nihar"}, "wa_id": "919000000001"}
                            ],
                            "messages": [
                                {
                                    "id": wamid,
                                    "from": "919000000001",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


@pytest.fixture
def client(monkeypatch):
    """A bare app with only the webhook routes.

    Deliberately not `app.main:app` — importing that starts four background
    loops and opens the real engine, none of which this suite is about.
    """
    monkeypatch.setattr(settings, "gupshup_callback_token", "tok-secret")
    monkeypatch.setattr(settings, "whatsapp_app_secret", SECRET)
    monkeypatch.setattr(settings, "whatsapp_verify_token", "verify-me")
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", False)

    api = FastAPI()
    api.include_router(webhooks.router)
    return AsyncClient(
        transport=ASGITransport(app=api), base_url="http://test"
    )


@pytest.fixture
def captured(monkeypatch):
    """Capture what the route hands to the background handler.

    ⚠️ PINS `inbound_queue_enabled` OFF, BECAUSE IT IS NOW ON IN A REAL
    DEPLOYMENT. `_queue_or_background` has two branches and this fixture is the
    background one — stubbing `handle_inbound` while the ambient setting sends
    the payload to the durable table captures nothing and the route 503s on a
    database these tests deliberately do not have. Read from `settings` rather
    than pinned, three transport-authentication tests turned red the day voice
    ordering was configured, which is a fact about the environment and not
    about the door they are testing. `test_the_queue_branch_still_acks` covers
    the other side.
    """
    calls: list[tuple[dict, ChannelProvider]] = []

    async def _fake(payload, provider):
        calls.append((payload, provider))

    monkeypatch.setattr(settings, "inbound_queue_enabled", False)
    monkeypatch.setattr(webhooks, "handle_inbound", _fake)
    return calls


@pytest.fixture
def queued(monkeypatch):
    """The other branch: what the route hands to the durable queue."""
    calls: list[tuple[dict, ChannelProvider]] = []

    async def _fake_enqueue(db, payload, provider):
        calls.append((payload, provider))
        return 1

    monkeypatch.setattr(settings, "inbound_queue_enabled", True)
    monkeypatch.setattr("app.messaging.inbox.enqueue", _fake_enqueue)
    return calls


def signed(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


# ------------------------------------------------------------ Gupshup's route


async def test_gupshup_accepts_a_correct_path_token(client, captured):
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/gupshup/tok-secret", json=envelope("pnid-1")
        )
    assert response.status_code == 200
    assert response.text == "EVENT_RECEIVED"
    assert captured[0][1] is ChannelProvider.gupshup


async def test_the_queue_branch_still_acks(client, queued):
    """⚠️ THE ACK IS THE WHOLE CONTRACT, ON EITHER BRANCH. With the durable
    queue on, the route persists before answering instead of scheduling a
    background task — and if that 200 does not go out, Meta retries a message
    that was in fact received."""
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/gupshup/tok-secret", json=envelope("pnid-1")
        )
    assert response.status_code == 200
    assert response.text == "EVENT_RECEIVED"
    assert queued[0][1] is ChannelProvider.gupshup


async def test_gupshup_rejects_a_wrong_path_token(client, captured):
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/gupshup/wrong", json=envelope("pnid-1")
        )
    assert response.status_code == 403
    assert captured == []


async def test_gupshup_refuses_everything_when_the_token_is_unset(
    client, captured, monkeypatch
):
    """An empty configured secret must never match an empty supplied one."""
    monkeypatch.setattr(settings, "gupshup_callback_token", "")
    async with client as http:
        for supplied in ("", "anything"):
            response = await http.post(
                f"/api/webhooks/whatsapp/gupshup/{supplied}", json=envelope("pnid-1")
            )
            assert response.status_code in (404, 503), supplied
    assert captured == []


# --------------------------------------------------------------- Meta's route


async def test_meta_accepts_a_correctly_signed_payload(client, captured):
    body = json.dumps(envelope("pnid-1")).encode()
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/meta",
            content=body,
            headers={"X-Hub-Signature-256": signed(body), "Content-Type": "application/json"},
        )
    assert response.status_code == 200
    assert captured[0][1] is ChannelProvider.meta_cloud


async def test_meta_rejects_an_unsigned_payload(client, captured):
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/meta", json=envelope("pnid-1")
        )
    assert response.status_code == 403
    assert captured == []


async def test_meta_rejects_a_wrongly_signed_payload(client, captured):
    body = json.dumps(envelope("pnid-1")).encode()
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/meta",
            content=body,
            headers={
                "X-Hub-Signature-256": signed(b"a different body"),
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 403
    assert captured == []


async def test_signature_check_fails_closed_when_the_secret_is_unset(monkeypatch):
    """The §23 bug, as a test.

    This used to return True whenever the secret was unset — and it WAS unset,
    on an endpoint already subscribed in Meta and exposed through a public
    tunnel. Anyone who learned the URL could forge a `messages` payload and
    place orders or empty carts.
    """
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", False)
    assert webhooks.verify_meta_signature(b"{}", None) is False
    assert webhooks.verify_meta_signature(b"{}", "sha256=deadbeef") is False

    # ...and the escape hatch is opt-in, explicit, and only reachable with the
    # secret genuinely absent.
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", True)
    assert webhooks.verify_meta_signature(b"{}", None) is True


async def test_meta_verification_handshake(client):
    async with client as http:
        ok = await http.get(
            "/api/webhooks/whatsapp/meta",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "verify-me",
                "hub.challenge": "12345",
            },
        )
        bad = await http.get(
            "/api/webhooks/whatsapp/meta",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "12345",
            },
        )

    assert ok.status_code == 200 and ok.text == "12345"
    assert bad.status_code == 403


async def test_a_malformed_body_still_gets_its_ack(client, captured):
    """A 200 must go out regardless, or the provider retries a payload that
    will never parse — and eventually disables the endpoint."""
    body = b"{not json"
    async with client as http:
        response = await http.post(
            "/api/webhooks/whatsapp/meta",
            content=body,
            headers={"X-Hub-Signature-256": signed(body)},
        )
    assert response.status_code == 200
    assert captured[0][0] == {}


# ------------------------------------------------------------ text extraction


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"type": "text", "text": {"body": "two biryanis"}}, "two biryanis"),
        ({"type": "button", "button": {"text": "Confirm order"}}, "Confirm order"),
        (
            {
                "type": "interactive",
                "interactive": {
                    "type": "list_reply",
                    "list_reply": {"id": "chicken_biryani", "title": "Chicken Biryani"},
                },
            },
            "Chicken Biryani",
        ),
        (
            {
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": "spice_medium", "title": "Medium"},
                },
            },
            "Medium",
        ),
        # Unsupported types are not routed, and must not become empty strings
        # the classifier then has to have an opinion about.
        ({"type": "image", "image": {"id": "media-1"}}, None),
        ({"type": "location", "location": {"latitude": 17.4}}, None),
        ({"type": "text", "text": {"body": ""}}, None),
    ],
)
def test_message_text_prefers_the_title_a_diner_actually_saw(message, expected):
    assert webhooks.message_text(message) == expected


# ----------------------------------------------------------- shared handling


async def test_unknown_tenant_is_recorded_and_dropped(
    monkeypatch, sessions, restaurant
):
    """Not silently ignored — the provider would redeliver forever."""
    from sqlalchemy import select

    from app.models.messaging import MessageStatus, ProcessedMessage

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    await webhooks.handle_inbound(
        envelope("nobody-owns-this"), ChannelProvider.gupshup
    )

    async with sessions() as db:
        row = (
            await db.execute(
                select(ProcessedMessage).where(
                    ProcessedMessage.provider_message_id == "wamid.A"
                )
            )
        ).scalar_one()

    assert row.restaurant_id is None
    assert row.status is MessageStatus.ignored


async def test_a_pipeline_failure_still_answers_the_diner(
    monkeypatch, sessions, db, restaurant, make_account
):
    """Meta already has its 200, so there is no retry coming.

    Silence after someone asks for food is the failure README §23 calls out;
    an honest "nothing changed in your cart" is the minimum.
    """
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    async def _explode(body, session, engine):
        raise HTTPException(500, "Could not handle that message.")

    monkeypatch.setattr(webhooks, "handle_message", _explode)

    sent: list[dict] = []

    class _Channel:
        async def send(self, payload):
            sent.append(payload)
            return "wamid.OUT"

        async def mark_read(self, message_id):
            return None

    async def _channel(session, restaurant_id):
        return _Channel()

    monkeypatch.setattr(webhooks.registry, "provider_for", _channel)

    await webhooks.handle_inbound(envelope("pnid-live"), ChannelProvider.gupshup)

    assert sent, "the diner was left with silence"
    assert "Nothing has changed in your cart" in sent[0]["text"]["body"]


async def test_both_providers_take_the_same_path(
    monkeypatch, sessions, db, restaurant, make_account
):
    """Past the door, a Gupshup delivery and a Meta delivery are one thing."""
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    seen: list[str] = []

    async def _pipeline(body, session, engine):
        seen.append(body.message)

        class _Out:
            duplicate = False
            reply = "Added 2 × Chicken Biryani."

        return _Out()

    monkeypatch.setattr(webhooks, "handle_message", _pipeline)

    sent: list[dict] = []

    class _Channel:
        async def send(self, payload):
            sent.append(payload)
            return "wamid.OUT"

        async def mark_read(self, message_id):
            return None

    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(_Channel())
    )

    await webhooks.handle_inbound(
        envelope("pnid-live", "two biryanis", "wamid.G"), ChannelProvider.gupshup
    )
    await webhooks.handle_inbound(
        envelope("pnid-live", "two biryanis", "wamid.M"), ChannelProvider.meta_cloud
    )

    assert seen == ["two biryanis", "two biryanis"]
    assert len(sent) == 2
    assert sent[0] == sent[1]


async def _returns(value):
    return value


async def test_a_duplicate_delivery_does_not_reply_twice(
    monkeypatch, sessions, db, restaurant, make_account
):
    """The cross-provider dedup that makes a zero-downtime cutover safe.

    During the overlap both providers may deliver the same `wamid`. The unique
    constraint on `processed_messages.provider_message_id` makes the second one
    a no-op; this asserts the webhook honours that rather than re-answering.
    """
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    class _Out:
        duplicate = True
        reply = "Added 2 × Chicken Biryani."

    async def _pipeline(body, session, engine):
        return _Out()

    monkeypatch.setattr(webhooks, "handle_message", _pipeline)

    sent: list[dict] = []

    class _Channel:
        async def send(self, payload):
            sent.append(payload)
            return "x"

        async def mark_read(self, message_id):
            return None

    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(_Channel())
    )

    await webhooks.handle_inbound(envelope("pnid-live"), ChannelProvider.gupshup)
    assert sent == []


# ------------------------------------------------- NOKVO's own number, not a
#                                                   restaurant's


def button_envelope(phone_number_id: str, reply_id: str, wamid="wamid.B"):
    """An interactive reply, which is how the platform bot's buttons come back."""
    payload = envelope(phone_number_id, wamid=wamid)
    payload["entry"][0]["changes"][0]["value"]["messages"][0] = {
        "id": wamid,
        "from": "919000000001",
        "type": "interactive",
        "interactive": {
            "type": "button_reply",
            "button_reply": {"id": reply_id, "title": "Find a place"},
        },
    }
    return payload


@pytest.fixture
def platform(monkeypatch):
    """The platform number configured, and its sends captured."""
    monkeypatch.setattr(settings, "platform_phone_number_id", "platform-pnid")
    monkeypatch.setattr(settings, "platform_access_token", "tok")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.example")

    sent: list[dict] = []

    class Capturing:
        async def send(self, payload):
            sent.append(payload)
            return "wamid.out"

        async def mark_read(self, _message_id):
            return None

    from app.channels import registry

    monkeypatch.setattr(registry, "platform_channel", lambda: Capturing())
    return sent


async def test_the_platform_number_reaches_the_bot(monkeypatch, sessions, platform):
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_inbound(
        envelope("platform-pnid", text="hi"), ChannelProvider.meta_cloud
    )

    assert len(platform) == 1
    assert platform[0]["interactive"]["type"] == "button"
    assert platform[0]["to"] == "919000000001"


async def test_a_restaurants_number_never_reaches_the_platform_bot(
    monkeypatch, sessions, db, restaurant, make_account, platform
):
    """⚠️ THE ASSERTION THAT NEEDS TWO NUMBERS TO MEAN ANYTHING.

    The platform bot has no menu and no cart. A tenant's message reaching it
    would silently turn that restaurant's ordering into a pair of links — so
    the branch is guarded by BOTH "resolves to no tenant" and "is the platform
    id", and this proves the first guard actually fires.
    """
    await make_account(restaurant, phone_number_id="tenant-pnid")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_inbound(
        envelope("tenant-pnid", text="hi"), ChannelProvider.meta_cloud
    )

    assert platform == [], "a tenant's diner was answered by the platform bot"


async def test_a_stranger_number_is_still_dropped(monkeypatch, sessions, platform):
    """The platform branch must not swallow every unroutable delivery — those
    still need recording, or the provider redelivers them forever."""
    from sqlalchemy import select

    from app.models.messaging import MessageStatus, ProcessedMessage

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    await webhooks.handle_inbound(
        envelope("nobody-owns-this", wamid="wamid.C"), ChannelProvider.gupshup
    )

    assert platform == []
    async with sessions() as db:
        row = (
            await db.execute(
                select(ProcessedMessage).where(
                    ProcessedMessage.provider_message_id == "wamid.C"
                )
            )
        ).scalar_one()
    assert row.status is MessageStatus.ignored


async def test_the_orders_button_returns_a_link_for_that_diner(
    monkeypatch, sessions, platform
):
    from app.platform_bot.handler import ORDERS
    from app.platform_bot.links import read_history_token

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_inbound(
        button_envelope("platform-pnid", ORDERS), ChannelProvider.meta_cloud
    )

    body = platform[0]["text"]["body"]
    token = body.split("/h/")[1].split()[0]
    assert read_history_token(token) == "919000000001"


async def test_nothing_is_sent_when_the_platform_has_no_credentials(
    monkeypatch, sessions
):
    """A number configured to reach the bot but with no token to answer from is
    a deployment fault, not a crash: it is logged and the delivery is dropped
    like any other unroutable one."""
    monkeypatch.setattr(settings, "platform_phone_number_id", "platform-pnid")
    monkeypatch.setattr(settings, "platform_access_token", "")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    await webhooks.handle_inbound(
        envelope("platform-pnid", wamid="wamid.D"), ChannelProvider.meta_cloud
    )  # must not raise
