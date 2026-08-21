"""The Gupshup control plane.

Two behaviours here are worth more than the rest put together: the partner
token being fetched exactly once under concurrency, and `subscription_matches`
refusing to say yes to a subscription that is not actually ours. The second is
README §2's first trap encoded as a function.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.channels.gupshup_partner import (
    GupshupPartnerClient,
    PartnerError,
    encode_meta_payload,
    _pick,
)



def _client() -> GupshupPartnerClient:
    return GupshupPartnerClient(email="partner@nokvo.org", password="secret")


# ------------------------------------------------------------- partner token


async def test_login_caches_the_partner_token(http):
    http.json(200, {"status": "success", "token": "jwt-1"})
    client = _client()

    assert await client.partner_token() == "jwt-1"
    assert await client.partner_token() == "jwt-1"
    assert len(http.requests) == 1


async def test_concurrent_callers_produce_exactly_one_login(http):
    """Single-flight. Gupshup rate-limits the login endpoint.

    Without the lock, N cold callers produce N logins — and this path is hit by
    the reconciler polling every mid-onboarding account at once, which is
    precisely a burst.
    """
    calls = 0

    def _handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"status": "success", "token": "jwt-1"})

    http.respond(_handle)
    client = _client()

    tokens = await asyncio.gather(*(client.partner_token() for _ in range(12)))

    assert tokens == ["jwt-1"] * 12
    assert calls == 1


async def test_expiry_triggers_exactly_one_refresh(http):
    issued = []

    def _handle(request):
        issued.append(1)
        return httpx.Response(200, json={"status": "success", "token": f"jwt-{len(issued)}"})

    http.respond(_handle)
    client = _client()

    assert await client.partner_token() == "jwt-1"
    client._token_expires_at = 0.0  # noqa: SLF001 — simulate the 24h boundary

    tokens = await asyncio.gather(*(client.partner_token() for _ in range(6)))
    assert tokens == ["jwt-2"] * 6
    assert len(issued) == 2


async def test_unset_credentials_refuse_permanently(http):
    client = GupshupPartnerClient(email="", password="")
    assert client.configured is False
    with pytest.raises(PartnerError) as excinfo:
        await client.partner_token()
    assert excinfo.value.permanent is True
    assert http.requests == []


async def test_401_invalidates_the_cached_token(http):
    """An expired token must be re-minted, not treated as a dead end."""
    client = _client()
    http.json(200, {"status": "success", "token": "jwt-1"})
    await client.partner_token()

    http.json(401, {"message": "unauthorized"})
    with pytest.raises(PartnerError) as excinfo:
        await client.app_details("gs-app-1")
    assert excinfo.value.permanent is False
    assert client._token is None  # noqa: SLF001


async def test_http_200_with_a_failure_envelope_is_a_failure(http):
    """Gupshup can refuse inside a 200.

    Treating that as success is how a tenant ends up recorded as connected
    while nothing was created.
    """
    client = _client()
    http.json(200, {"status": "error", "message": "app name already taken"})
    with pytest.raises(PartnerError, match="already taken"):
        await client.partner_token()


async def test_non_json_success_is_a_failure(http):
    client = _client()
    http.respond(lambda request: httpx.Response(200, text="<html>maintenance</html>"))
    with pytest.raises(PartnerError, match="non-JSON"):
        await client.partner_token()


async def test_transport_failure_is_retryable(http):
    def _boom(request):
        raise httpx.ConnectError("dns")

    http.respond(_boom)
    with pytest.raises(PartnerError) as excinfo:
        await _client().partner_token()
    assert excinfo.value.permanent is False


# ------------------------------------------------------------------- the apps


async def test_create_app_returns_the_id(http):
    client = _client()

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        return httpx.Response(200, json={"status": "success", "appId": "gs-app-9"})

    http.respond(_handle)
    assert (await client.create_app("nokvo-dine-spice-route"))["app_id"] == "gs-app-9"


async def test_app_token_is_fetched_with_the_partner_token(http):
    client = _client()
    seen: dict[str, str] = {}

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        seen["header"] = request.headers.get("token", "")
        return httpx.Response(200, json={"status": "success", "token": {"token": "app-tok"}})

    http.respond(_handle)
    assert await client.app_token("gs-app-9") == "app-tok"
    assert seen["header"] == "jwt"


async def test_signup_link_asks_for_a_cached_not_regenerated_link(http):
    """`regenerate=false`. The generation cap is 5 per app."""
    client = _client()

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        assert request.url.params["regenerate"] == "false"
        assert request.url.params["user"] == "spice_route"
        return httpx.Response(
            200, json={"status": "success", "link": "https://gupshup.io/embed/abc"}
        )

    http.respond(_handle)
    link = await client.signup_link("gs-app-9", user="spice_route")
    assert link == "https://gupshup.io/embed/abc"


async def test_app_details_normalises_the_provider_shape(http):
    client = _client()

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        return httpx.Response(200, json={
            "status": "success",
            "partnerApps": {
                "wabaId": "waba-77",
                "phoneNumberId": "pnid-77",
                "phone": "+919000000000",
                "verifiedName": "Spice Route Kitchen",
                "businessId": "biz-77",
                "qualityRating": "GREEN",
                "messagingLimit": "TIER_1K",
                "live": True,
                "healthStatus": "active",
            },
        })

    http.respond(_handle)
    details = await client.app_details("gs-app-9")

    assert details["waba_id"] == "waba-77"
    assert details["phone_number_id"] == "pnid-77"
    assert details["meta_business_id"] == "biz-77"
    assert details["verified_name"] == "Spice Route Kitchen"
    assert details["quality_rating"] == "GREEN"
    assert details["live"] is True
    assert details["healthy"] is True


async def test_suspended_account_is_not_healthy(http):
    client = _client()

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        return httpx.Response(200, json={
            "status": "success",
            "partnerApps": {"wabaId": "w", "phoneNumberId": "p", "healthStatus": "SUSPENDED"},
        })

    http.respond(_handle)
    assert (await client.app_details("gs-app-9"))["healthy"] is False


# ------------------------------------------------------------ subscriptions
#
# README §2's first trap: subscribing and being subscribed are different facts.


def _with_subscriptions(subs: list[dict]):
    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        return httpx.Response(200, json={"status": "success", "subscriptions": subs})

    return _handle


OURS = "https://api.nokvo.dine/api/webhooks/whatsapp/gupshup/tok"


async def test_subscription_matches_our_v3_url(http):
    http.respond(_with_subscriptions([{"url": OURS, "version": 3}]))
    assert await _client().subscription_matches("gs-app-9", OURS) is True


async def test_a_subscription_pointing_elsewhere_does_not_count(http):
    """The exact §2 failure: something IS subscribed, just not us."""
    http.respond(
        _with_subscriptions([{"url": "https://someone-else.example/hook", "version": 3}])
    )
    assert await _client().subscription_matches("gs-app-9", OURS) is False


async def test_a_v2_subscription_does_not_count(http):
    """v2 delivers Gupshup's own envelope, not Meta's.

    Accepting it would silently reintroduce a translation layer — the inbound
    handler would receive a shape it does not parse, and every diner message
    would be dropped with the account showing as healthy.
    """
    http.respond(_with_subscriptions([{"url": OURS, "version": 2}]))
    assert await _client().subscription_matches("gs-app-9", OURS) is False


async def test_no_subscriptions_at_all(http):
    http.respond(_with_subscriptions([]))
    assert await _client().subscription_matches("gs-app-9", OURS) is False


async def test_set_subscription_requests_version_3(http):
    client = _client()
    sent: dict[str, str] = {}

    def _handle(request):
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"status": "success", "token": "jwt"})
        sent.update(dict(httpx.QueryParams(request.content.decode())))
        return httpx.Response(200, json={"status": "success"})

    http.respond(_handle)
    await client.set_subscription("gs-app-9", OURS, tag="nokvo-dine")

    assert sent["version"] == "3"
    assert sent["url"] == OURS


# ----------------------------------------------------------------- utilities


def test_pick_walks_dotted_paths_and_falls_through():
    payload = {"a": {"b": "deep"}, "c": "", "d": "shallow"}
    assert _pick(payload, "a.b") == "deep"
    assert _pick(payload, "missing", "d") == "shallow"
    assert _pick(payload, "c", "d") == "shallow"  # empty string is not a value
    assert _pick(payload, "nope", default="fallback") == "fallback"


def test_encode_meta_payload_json_encodes_nested_objects_only():
    encoded = encode_meta_payload(
        {"messaging_product": "whatsapp", "to": "91900", "text": {"body": "hi"}}
    )
    assert encoded["messaging_product"] == "whatsapp"
    assert encoded["text"] == '{"body":"hi"}'


def test_encode_meta_payload_lowercases_booleans():
    """Python's `True` would go across as the string "True", which Meta rejects."""
    assert encode_meta_payload({"preview_url": False})["preview_url"] == "false"
