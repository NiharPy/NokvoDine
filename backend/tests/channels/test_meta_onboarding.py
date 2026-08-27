"""Embedded Signup against Meta's Graph API.

The test that matters most is
`test_subscription_that_does_not_read_back_as_ours_is_not_verified`. Everything
else here is ordinary request-shaping; that one is the regression test for
README §2 — webhooks silently going nowhere for hours because the WABA was
subscribed to Meta's own 1P app rather than to NOKVO Dine, with every dashboard
showing a saved callback URL and none of them showing whose it was.

These drive the real provider through `httpx.MockTransport` (the `http`
fixture) rather than a mock object, so URL building, query parameters and
headers are genuinely exercised — a test asserting against a mock's recorded
kwargs would pass with the app secret in the wrong parameter.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.onboarding.meta import MetaOnboardingProvider
from app.onboarding.provider import OnboardingError

APP_ID = "1380264684311808"
OTHER_APP_ID = "9999999999999999"  # Meta's 1P app, in the §2 incident
WABA = "waba-123"
PNID = "pnid-456"
TOKEN = "business-token"


@pytest.fixture
def meta(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "whatsapp_app_id", APP_ID)
    monkeypatch.setattr(settings, "whatsapp_app_secret", "app-secret")
    return MetaOnboardingProvider()


def _subscribed(*app_ids: str) -> dict:
    """A `GET /{waba}/subscribed_apps` body listing exactly these apps."""
    return {
        "data": [
            {"whatsapp_business_api_data": {"id": a, "name": f"app-{a}"}}
            for a in app_ids
        ]
    }


# ------------------------------------------------------------------ configured


def test_unconfigured_without_app_id(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "whatsapp_app_id", "")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "s")
    assert MetaOnboardingProvider().configured is False


async def test_unconfigured_refuses_permanently(monkeypatch, http):
    from app.core.config import settings

    monkeypatch.setattr(settings, "whatsapp_app_id", "")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")

    with pytest.raises(OnboardingError) as caught:
        await MetaOnboardingProvider().exchange_code("c")
    assert caught.value.permanent is True
    assert not http.requests  # refused before any network call


# --------------------------------------------------------------- code exchange


async def test_code_exchange_sends_app_credentials_and_returns_the_token(meta, http):
    http.json(200, {"access_token": TOKEN, "token_type": "bearer"})

    assert await meta.exchange_code("the-code") == TOKEN

    request = http.last
    assert request.method == "GET"
    assert "/oauth/access_token" in str(request.url)
    params = dict(request.url.params)
    assert params["client_id"] == APP_ID
    assert params["client_secret"] == "app-secret"
    assert params["code"] == "the-code"
    # This flow has neither, unlike ordinary Facebook Login.
    assert "grant_type" not in params
    assert "redirect_uri" not in params


async def test_a_response_without_a_token_is_a_loud_permanent_failure(meta, http):
    """The silent-empty-token case.

    Returning "" here would store an empty credential, encrypt it, and surface
    only when the first diner's message failed to send.
    """
    http.json(200, {"token_type": "bearer"})

    with pytest.raises(OnboardingError) as caught:
        await meta.exchange_code("the-code")
    assert caught.value.permanent is True
    assert "no access_token" in str(caught.value)


async def test_an_empty_code_never_reaches_graph(meta, http):
    with pytest.raises(OnboardingError):
        await meta.exchange_code("")
    assert not http.requests


# ---------------------------------------------------------- phone registration


async def test_register_posts_messaging_product_and_pin(meta, http):
    http.json(200, {"success": True})

    assert await meta.register_phone(PNID, TOKEN, "581063") is True

    request = http.last
    assert request.method == "POST"
    assert f"/{PNID}/register" in str(request.url)
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "messaging_product": "whatsapp",
        "pin": "581063",
    }


@pytest.mark.parametrize("pin", ["12345", "1234567", "abcdef", "", "12a456"])
async def test_a_pin_that_is_not_six_digits_is_refused_locally(meta, http, pin):
    with pytest.raises(OnboardingError) as caught:
        await meta.register_phone(PNID, TOKEN, pin)
    assert caught.value.permanent is True
    assert not http.requests


# ------------------------------------------------------- subscription read-back


async def test_an_already_subscribed_waba_is_not_resubscribed(meta, http):
    http.respond(lambda r: httpx.Response(200, json=_subscribed(APP_ID)))

    assert await meta.ensure_subscription(WABA, TOKEN) is True
    assert [r.method for r in http.requests] == ["GET"]  # no redundant POST


async def test_subscribing_then_reading_back_confirms_it(meta, http):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"success": True})
        # Absent on the first read, present after the POST.
        listed = _subscribed(APP_ID) if "POST" in calls else _subscribed()
        return httpx.Response(200, json=listed)

    http.respond(handler)

    assert await meta.ensure_subscription(WABA, TOKEN) is True
    assert calls == ["GET", "POST", "GET"]  # read, write, re-read


async def test_subscription_that_does_not_read_back_as_ours_is_not_verified(
    meta, http, caplog
):
    """README §2, as a test.

    Meta accepts the POST and answers `{"success": true}` — then the list comes
    back naming somebody else's app. That is exactly the shape of the incident:
    a saved subscription that was never ours. `success` is not evidence.
    """
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json=_subscribed(OTHER_APP_ID))

    http.respond(handler)

    assert await meta.ensure_subscription(WABA, TOKEN) is False
    assert "does not read back as subscribed" in caplog.text


async def test_the_read_back_reaches_into_the_nested_wrapper(meta, http):
    """The app id sits one level deeper than the response shape suggests."""
    http.json(200, {"data": [{"whatsapp_business_api_data": {"id": APP_ID}}]})
    assert await meta.ensure_subscription(WABA, TOKEN) is True

    http.json(200, {"data": [{"id": APP_ID}]})  # id at the WRONG level
    assert await meta.ensure_subscription(WABA, TOKEN) is False


# ------------------------------------------------------------------ poll state


async def test_poll_reads_the_waba_and_its_first_number(meta, http):
    def handler(request: httpx.Request) -> httpx.Response:
        if "phone_numbers" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": PNID,
                            "display_phone_number": "+91 90000 00001",
                            "verified_name": "Victim Biryani House",
                            "quality_rating": "GREEN",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "id": WABA,
                "status": "ACTIVE",
                "on_behalf_of_business_info": {"id": "biz-1"},
                "whatsapp_business_manager_messaging_limit": "TIER_1K",
            },
        )

    http.respond(handler)
    state = await meta.poll_status(WABA, TOKEN)

    assert state.waba_id == WABA
    assert state.phone_number_id == PNID
    assert state.display_phone_number == "+91 90000 00001"
    assert state.verified_name == "Victim Biryani House"
    assert state.meta_business_id == "biz-1"
    assert state.quality_rating == "GREEN"
    assert state.messaging_limit == "TIER_1K"
    assert state.healthy is True
    assert state.complete is True


async def test_a_waba_meta_has_stopped_is_not_healthy(meta, http):
    def handler(request: httpx.Request) -> httpx.Response:
        if "phone_numbers" in str(request.url):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"id": WABA, "status": "RESTRICTED"})

    http.respond(handler)
    state = await meta.poll_status(WABA, TOKEN)

    assert state.healthy is False
    # No number yet, so nothing should be promoted on this.
    assert state.complete is False


# --------------------------------------------------------------- error mapping


@pytest.mark.parametrize(
    "status,permanent",
    [(400, True), (403, True), (404, True), (429, False), (500, False), (503, False)],
)
async def test_transient_and_permanent_split_follows_the_status(
    meta, http, status, permanent
):
    http.json(status, {"error": {"message": "nope"}})

    with pytest.raises(OnboardingError) as caught:
        await meta.exchange_code("c")
    assert caught.value.permanent is permanent


async def test_graph_saying_is_transient_overrides_the_status_code(meta, http):
    """A 400 that Graph itself calls temporary is temporary.

    The status code alone would park this permanently and lose the tenant's
    onboarding to an overloaded Graph.
    """
    http.json(400, {"error": {"message": "try again", "is_transient": True}})

    with pytest.raises(OnboardingError) as caught:
        await meta.exchange_code("c")
    assert caught.value.permanent is False


async def test_a_transport_failure_is_never_permanent(meta, http):
    http.respond(lambda r: (_ for _ in ()).throw(httpx.ConnectError("no route")))

    with pytest.raises(OnboardingError) as caught:
        await meta.exchange_code("c")
    assert caught.value.permanent is False
    assert "unreachable" in str(caught.value)


async def test_the_graph_error_message_is_surfaced_not_swallowed(meta, http):
    http.json(
        403,
        {"error": {"message": "(#200) Requires whatsapp_business_management", "code": 200}},
    )

    with pytest.raises(OnboardingError) as caught:
        await meta.ensure_subscription(WABA, TOKEN)
    # The Standard-vs-Advanced failure has to be readable in the log, because
    # it is the one an operator will actually hit.
    assert "whatsapp_business_management" in str(caught.value)


# ------------------------------------------------------- the grant, not the DOM


def _debug(*wabas: str, app_id: str = APP_ID, valid: bool = True) -> dict:
    return {
        "data": {
            "app_id": app_id,
            "is_valid": valid,
            "granular_scopes": [
                {"scope": "whatsapp_business_messaging", "target_ids": list(wabas)},
                {"scope": "whatsapp_business_management", "target_ids": list(wabas)},
            ],
        }
    }


async def test_the_waba_is_derived_from_the_grant_not_the_browser(meta, http):
    http.json(200, _debug(WABA))
    assert await meta.resolve_waba(TOKEN) == WABA

    params = dict(http.last.url.params)
    assert params["input_token"] == TOKEN
    # App-token form, not a bearer header.
    assert params["access_token"] == f"{APP_ID}|app-secret"
    assert "Authorization" not in http.last.headers


async def test_a_hint_naming_an_ungranted_waba_is_refused(meta, http):
    """The confused-deputy case.

    A signed-in restaurant posting somebody else's WABA id must not have NOKVO
    attach to a business it was never granted.
    """
    http.json(200, _debug(WABA))

    with pytest.raises(OnboardingError) as caught:
        await meta.resolve_waba(TOKEN, hint="someone-elses-waba")
    assert caught.value.permanent is True
    assert "not granted" in str(caught.value)


async def test_a_hint_may_narrow_when_several_were_granted(meta, http):
    http.json(200, _debug(WABA, "waba-second"))
    assert await meta.resolve_waba(TOKEN, hint="waba-second") == "waba-second"


async def test_several_wabas_and_no_hint_refuses_rather_than_guessing(meta, http):
    http.json(200, _debug(WABA, "waba-second"))

    with pytest.raises(OnboardingError) as caught:
        await meta.resolve_waba(TOKEN)
    assert "must say which one" in str(caught.value)


async def test_a_token_minted_for_another_app_is_refused(meta, http):
    http.json(200, _debug(WABA, app_id="9999999999"))

    with pytest.raises(OnboardingError) as caught:
        await meta.resolve_waba(TOKEN)
    assert caught.value.permanent is True
    assert "not ours" in str(caught.value)


async def test_an_invalid_token_is_refused(meta, http):
    http.json(200, _debug(WABA, valid=False))

    with pytest.raises(OnboardingError):
        await meta.resolve_waba(TOKEN)


async def test_an_empty_grant_names_the_permission_that_is_missing(meta, http):
    """This test documents the Standard-vs-Advanced failure.

    Without Advanced `whatsapp_business_management`, a customer's WABA never
    appears in `target_ids` — the grant simply does not carry it. The day the
    permission is upgraded, this assertion is what changes.
    """
    http.json(200, _debug())

    with pytest.raises(OnboardingError) as caught:
        await meta.resolve_waba(TOKEN)
    assert caught.value.permanent is True
    assert "ADVANCED whatsapp_business_management" in str(caught.value)
