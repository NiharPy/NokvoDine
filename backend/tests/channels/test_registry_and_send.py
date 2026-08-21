"""Outbound: which channel a tenant gets, and what it puts on the wire.

The parity assertion here is the one that makes the cutover cheap — the same
message, built once, reaching Meta by two different routes. If these two ever
need different payload construction, the seam has leaked.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.channels import payloads, registry
from app.channels.base import NullChannel, SendError
from app.channels.gupshup import GupshupChannel
from app.channels.meta import MetaChannel
from app.core import crypto
from app.core.config import settings
from app.models.whatsapp import ChannelProvider, ConnectionStatus


TO = "919000000001"


# --------------------------------------------------------------- the registry


async def test_gupshup_tenant_gets_a_gupshup_channel(db, restaurant, make_account):
    await make_account(restaurant, provider=ChannelProvider.gupshup)
    channel = await registry.provider_for(db, restaurant.id)
    assert isinstance(channel, GupshupChannel)
    assert channel.configured


async def test_meta_tenant_gets_a_meta_channel(db, restaurant, make_account):
    await make_account(restaurant, provider=ChannelProvider.meta_cloud)
    channel = await registry.provider_for(db, restaurant.id)
    assert isinstance(channel, MetaChannel)
    assert channel.configured


async def test_provider_is_per_tenant(db, restaurant, other_restaurant, make_account):
    """The column that makes a gradual cutover possible.

    One restaurant on each provider, at the same time, in the same process. If
    this ever fails, migration becomes a flag day.
    """
    await make_account(restaurant, provider=ChannelProvider.gupshup)
    await make_account(other_restaurant, provider=ChannelProvider.meta_cloud)

    assert isinstance(await registry.provider_for(db, restaurant.id), GupshupChannel)
    assert isinstance(
        await registry.provider_for(db, other_restaurant.id), MetaChannel
    )


async def test_no_connection_yields_a_null_channel_not_none(db, restaurant):
    channel = await registry.provider_for(db, restaurant.id)
    assert isinstance(channel, NullChannel)
    assert channel.configured is False


async def test_null_channel_failure_is_retryable_not_permanent(db, restaurant):
    """A queued notification must WAIT for a connection, not be thrown away.

    `permanent=True` would make `Notifier` park the row after one attempt, so a
    restaurant that connects an hour later would never receive the backlog.
    """
    channel = await registry.provider_for(db, restaurant.id)
    with pytest.raises(SendError) as excinfo:
        await channel.send(payloads.text(TO, "hello"))
    assert excinfo.value.permanent is False


@pytest.mark.parametrize(
    "status",
    [ConnectionStatus.pending, ConnectionStatus.awaiting_meta, ConnectionStatus.retired],
)
async def test_inactive_connection_cannot_send(db, restaurant, make_account, status):
    await make_account(restaurant, status=status)
    channel = await registry.provider_for(db, restaurant.id)

    assert isinstance(channel, NullChannel)
    # The refusal names the actual state, so an operator reading a queued
    # notification's `last_error` learns why rather than that it "failed".
    with pytest.raises(SendError, match=status.value):
        await channel.send(payloads.text(TO, "hello"))


def _reason(channel: NullChannel) -> str:
    return channel._reason  # noqa: SLF001 — the message is the assertion


async def test_missing_credentials_yields_null(db, restaurant, make_account):
    await make_account(restaurant, credentials=False)
    channel = await registry.provider_for(db, restaurant.id)
    assert isinstance(channel, NullChannel)
    assert "app token" in _reason(channel)


async def test_unset_crypto_key_refuses_rather_than_sending(
    db, restaurant, make_account, monkeypatch
):
    """No key must mean no send — never a fallback to an unencrypted read."""
    await make_account(restaurant)
    registry.invalidate()
    monkeypatch.setattr(settings, "whatsapp_credentials_key", "")
    crypto.reset_cache()

    channel = await registry.provider_for(db, restaurant.id)
    assert isinstance(channel, NullChannel)
    assert "whatsapp_credentials_key" in _reason(channel)


async def test_none_restaurant_yields_null(db):
    """Reachable: `Notification.restaurant_id` is ON DELETE SET NULL."""
    assert isinstance(await registry.provider_for(db, None), NullChannel)


# ------------------------------------------------------------------ the wire


async def test_meta_send_puts_json_on_the_wire(http):
    http.json(200, {"messages": [{"id": "wamid.OUT"}]})
    channel = MetaChannel("meta-token", "106540352242922")

    assert await channel.send(payloads.text(TO, "Added to your cart.")) == "wamid.OUT"

    request = http.last
    assert request.method == "POST"
    assert str(request.url) == (
        "https://graph.facebook.com/v23.0/106540352242922/messages"
    )
    assert request.headers["authorization"] == "Bearer meta-token"
    assert json.loads(request.content) == payloads.text(TO, "Added to your cart.")


async def test_gupshup_send_puts_form_encoded_meta_payload_on_the_wire(http):
    http.json(200, {"messages": [{"id": "wamid.OUT"}]})
    channel = GupshupChannel("gs-app-1", "gs-app-token")

    assert await channel.send(payloads.text(TO, "Added to your cart.")) == "wamid.OUT"

    request = http.last
    assert str(request.url) == (
        "https://partner.gupshup.io/partner/app/gs-app-1/v3/message"
    )
    # Note the header shape: Gupshup takes a bare token, NOT "Bearer <token>".
    assert request.headers["authorization"] == "gs-app-token"
    assert request.headers["content-type"].startswith(
        "application/x-www-form-urlencoded"
    )


async def test_both_providers_carry_the_identical_message(http):
    """The seam's whole promise, asserted directly.

    One payload, built once by `payloads.py`, reaches Meta by both routes with
    the same content. Only URL, auth header and encoding differ — which is what
    lets a tenant move providers without anything above this layer noticing.
    """
    sections = [{"title": "Biryani", "rows": [{"id": "cb", "title": "Chicken Biryani"}]}]
    payload = payloads.list_(TO, "Menu", "What can I get you?", "Browse", sections)

    http.json(200, {"messages": [{"id": "wamid.OUT"}]})
    await MetaChannel("meta-token", "106540352242922").send(payload)
    meta_request = http.last

    await GupshupChannel("gs-app-1", "gs-app-token").send(payload)
    gupshup_request = http.last

    from_meta = json.loads(meta_request.content)

    form = httpx.QueryParams(gupshup_request.content.decode())
    from_gupshup = {
        key: (json.loads(value) if value.startswith(("{", "[")) else value)
        for key, value in form.items()
    }

    assert from_meta == payload
    assert from_gupshup == payload


async def test_4xx_is_permanent_and_5xx_is_not(http):
    channel = GupshupChannel("gs-app-1", "gs-app-token")

    http.json(400, {"message": "invalid recipient"})
    with pytest.raises(SendError) as bad_request:
        await channel.send(payloads.text(TO, "x"))
    assert bad_request.value.permanent is True

    http.json(503, {"message": "upstream down"})
    with pytest.raises(SendError) as unavailable:
        await channel.send(payloads.text(TO, "x"))
    assert unavailable.value.permanent is False


async def test_429_is_retryable(http):
    """Rate limiting is the one 4xx that a retry does fix."""
    http.json(429, {"message": "slow down"})
    with pytest.raises(SendError) as excinfo:
        await MetaChannel("t", "p").send(payloads.text(TO, "x"))
    assert excinfo.value.permanent is False


async def test_gupshup_401_is_retryable(http):
    """An expired app token is refreshable — parking it would silence a tenant."""
    http.json(401, {"message": "token expired"})
    with pytest.raises(SendError) as excinfo:
        await GupshupChannel("gs-app-1", "stale").send(payloads.text(TO, "x"))
    assert excinfo.value.permanent is False


async def test_transport_failure_is_never_permanent(http):
    def _boom(request):
        raise httpx.ConnectError("dns went away")

    http.respond(_boom)
    with pytest.raises(SendError) as excinfo:
        await MetaChannel("t", "p").send(payloads.text(TO, "x"))
    assert excinfo.value.permanent is False


async def test_mark_read_never_raises(http):
    """A read receipt is a courtesy; it must not cost the diner their reply."""
    http.json(500, {"message": "nope"})
    await MetaChannel("t", "p").mark_read("wamid.IN")
    await GupshupChannel("a", "b").mark_read("wamid.IN")
