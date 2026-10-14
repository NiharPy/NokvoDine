"""Giving every WABA the order flow, without a human clicking anything.

WHY THIS IS A FILE. `whatsapp_accounts.cart_flow_id` was set by hand exactly
once, on restaurant 1. Restaurants 97 and 98 had null, which meant the flow
reached nobody — a per-tenant asset that only a person can create is a
per-tenant asset that mostly does not exist.

Every Graph call is faked. These assert the CONTRACT — which endpoint, which
shape, and what is done with the answer — because the answer is where Meta puts
the interesting part: a flow with a broken layout comes back as HTTP 200 with
`validation_errors` in the body, and a caller that only checks the status code
stores an id for a form that never renders.
"""

from __future__ import annotations

import json

import pytest

from app.onboarding.meta import MetaOnboardingProvider, OnboardingError

WABA = "1883338595976435"
TOKEN = "EAA-test"
NAME = "NOKVO Dine order"
FLOW = {"version": "7.0", "screens": []}


class _Graph:
    """Records every call and answers from a scripted queue."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []

    async def __call__(self, method, path, **kwargs):
        self.calls.append({"method": method, "path": path, **kwargs})
        if not self.answers:
            return {}
        return self.answers.pop(0)


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.settings.whatsapp_app_id", "1380264684311808"
    )
    monkeypatch.setattr("app.core.config.settings.whatsapp_app_secret", "secret")
    return MetaOnboardingProvider()


async def test_a_waba_with_no_flow_gets_one_created_with_its_json(
    provider, monkeypatch
):
    graph = _Graph({"data": []}, {"id": "9001", "success": True})
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    assert result["validation_errors"] == []

    listed, created = graph.calls
    assert listed["path"] == f"{WABA}/flows"
    assert created["method"] == "POST"
    assert created["path"] == f"{WABA}/flows"
    assert created["json"]["name"] == NAME
    # The JSON travels as a STRING on create — Meta's `flow_json` parameter is
    # a serialised document, not a nested object.
    assert json.loads(created["json"]["flow_json"]) == FLOW


async def test_creation_never_publishes(provider, monkeypatch):
    """Publishing is one-way: Meta says a published flow "cannot be deleted or
    updated afterwards". It is not something provisioning should do on its own.
    """
    graph = _Graph({"data": []}, {"id": "9001"})
    monkeypatch.setattr(provider, "_request", graph)

    await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert "publish" not in graph.calls[1]["json"]
    assert all("publish" not in call["path"] for call in graph.calls)


async def test_no_endpoint_contract_is_attached(provider, monkeypatch):
    """`endpoint_uri` and `application_id` belong to a data-exchange flow.

    This one has no endpoint by design. Sending either would tell Meta to expect
    a server that does not exist, and the flow would be marked unhealthy for
    failing checks against it.
    """
    graph = _Graph({"data": []}, {"id": "9001"})
    monkeypatch.setattr(provider, "_request", graph)

    await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert "endpoint_uri" not in graph.calls[1]["json"]
    assert "application_id" not in graph.calls[1]["json"]


async def test_an_existing_draft_is_updated_as_multipart_not_recreated(
    provider, monkeypatch, cdn
):
    """Idempotent by NAME. Matching on a stored id would create a second flow
    called the same thing every time a WABA was replaced.

    ⚠️ **THE DRAFT HAS TO DIFFER NOW (§237).** This passed a draft whose JSON
    was identical to what the code builds, and such a flow is ADOPTED rather
    than overwritten — nothing needs replacing. The update path is for a draft
    whose JSON has genuinely moved on, which is what this now sets up. What the
    test is really about survives unchanged: when an update does happen it is
    multipart form-data against `/<id>/assets`, because that is the only
    documented way to replace a flow's JSON.
    """
    listing = cdn({"version": "7.0", "screens": [{"id": "OLD"}]})
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "DRAFT"}]},
        listing,
        {"success": True, "validation_errors": []},
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    updated = next(
        c for c in graph.calls if c["method"] == "POST" and "assets" in c["path"]
    )
    assert updated["path"] == "9001/assets"
    # Meta's words: "the file must be attached as form-data".
    assert updated["data"] == {"name": "flow.json", "asset_type": "FLOW_JSON"}
    filename, payload, content_type = updated["files"]["file"]
    assert filename == "flow.json"
    assert content_type == "application/json"
    assert json.loads(payload) == FLOW


async def test_a_flow_belonging_to_another_name_is_left_alone(
    provider, monkeypatch
):
    graph = _Graph(
        {"data": [{"id": "7", "name": "Someone else's flow", "status": "DRAFT"}]},
        {"id": "9001"},
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    assert graph.calls[1]["path"] == f"{WABA}/flows"  # created, not updated


def _assets(flow_json=FLOW):
    """Meta's `/assets` answer, and the CDN body behind it.

    `published_flow_json` makes two hops — the asset listing through Graph, then
    an unauthenticated GET of the pre-signed `download_url` — so a fake that
    scripts only the first makes every adoption read as UNREADABLE.
    """
    import json as _json

    class _CDN:
        status_code = 200
        text = _json.dumps(flow_json)

    async def _get(url, **kwargs):
        return _CDN()

    return (
        {"data": [{"asset_type": "FLOW_JSON", "download_url": "https://cdn/x"}]},
        _get,
    )


@pytest.fixture
def cdn(monkeypatch):
    """Answer the CDN hop with whatever JSON the test says is published."""
    def _install(flow_json=FLOW):
        listing, getter = _assets(flow_json)

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, **kwargs):
                return await getter(url, **kwargs)

        monkeypatch.setattr(
            "app.onboarding.meta.httpx.AsyncClient", lambda **kw: _Client()
        )
        return listing

    return _install


async def test_a_published_flow_is_adopted_rather_than_edited(
    provider, monkeypatch, cdn
):
    """⚠️ **THE REFUSAL THAT TOOK EVERY FLOW ON THE LIVE TENANT OUT OF SERVICE.**

    This used to raise, reasoning that "Meta rejects the update anyway;
    swallowing that would leave the tenant on an old layout while reporting
    success". The first clause became false — editing a published Flow is
    documented — and the second was answering a question nobody had asked. The
    caller is not offered an old layout: every one of them stores what this
    returns and catches this exception into a `log.warning`, so the raise left
    the COLUMN NULL, and a null column means `not_provisioned` and the chat
    path, on every tick, forever.

    Restaurant 15 on 2026-10-11, the only tenant in production: five flow names
    the code asks for, all PUBLISHED on the WABA, all five columns NULL. The
    only flow that worked was the one the reconciler had created itself as a
    draft — so the column was written before anybody published it.

    ⚠️ ADOPTION IS NOT AN EDIT, which is the whole reason it is allowed. One
    Graph call, the list; nothing is written to Meta.
    """
    listing = cdn(FLOW)
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001", "the id is the thing the caller needs"
    assert result["status"] == "PUBLISHED"
    assert result["validation_errors"] == []
    assert [c["method"] for c in graph.calls] == ["GET", "GET"], (
        "adopting must not write to Meta"
    )


async def test_adoption_is_announced_rather_than_silent(
    provider, monkeypatch, caplog, cdn
):
    """⚠️ IT MEANS WE LOST THE ID OF A LIVE FLOW, which is worth a line.

    Each `_provision_*` returns early while its stored id still carries the
    current name, so reaching the adoption branch at all says the column was
    null or pointed elsewhere. Recovering silently would make the next
    occurrence just as hard to find as this one was.
    """
    import logging

    listing = cdn(FLOW)
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    with caplog.at_level(logging.WARNING):
        await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert "9001" in caplog.text
    assert NAME in caplog.text
    assert "not edited" in caplog.text


async def test_a_published_flow_is_never_edited_back_into_draft(
    provider, monkeypatch, cdn
):
    """⚠️ **THE HALF OF THE OLD REFUSAL THAT WAS RIGHT, PINNED SEPARATELY.**

    An edit returns a Flow to DRAFT — Meta's Lifecycle page — and a DRAFT
    renders only to numbers holding a role on the app. This function is reached
    by the hourly reconciler, so a `POST /<FLOW_ID>/assets` against a published
    object would take a live checkout out of service until somebody noticed.
    Adoption must not have quietly become an update.
    """
    listing = cdn(FLOW)
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert [c["method"] for c in graph.calls] == ["GET", "GET"], "reads only"
    assert not any(c.get("files") for c in graph.calls), "no JSON was uploaded"


async def test_validation_errors_are_returned_rather_than_swallowed(
    provider, monkeypatch
):
    """THE TRAP THIS GUARDS. Meta answers 200 and puts the problem in the body.

    A caller that trusted the status code would store the id of a form that
    renders blank on a diner's phone.
    """
    problem = {
        "error": "INVALID_PROPERTY_VALUE",
        "message": "Invalid value found for property 'type'.",
    }
    graph = _Graph({"data": []}, {"id": "9001", "validation_errors": [problem]})
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["validation_errors"] == [problem]


async def test_find_flow_reports_absence_rather_than_raising(provider, monkeypatch):
    monkeypatch.setattr(provider, "_request", _Graph({"data": []}))

    assert await provider.find_flow(WABA, TOKEN, NAME) is None


async def test_the_generated_flow_json_survives_a_round_trip():
    """It is sent as a serialised string, so it has to be serialisable.

    A `datetime`, a `Decimal` or a set slipped into the layout would raise here
    rather than at provisioning time on somebody's onboarding.
    """
    from app.chat import flow as flowmod

    assert json.loads(json.dumps(flowmod.flow_json())) == flowmod.flow_json()


async def test_a_published_flow_whose_json_differs_is_not_adopted(
    provider, monkeypatch, cdn
):
    """⚠️ **§223 ADOPTED ON TRUST AND PUT A BROKEN FORM IN FRONT OF DINERS.**

    The argument was that the name IS the version — stated on every `NAME`
    constant in `app/chat/` — so a PUBLISHED flow bearing the name we just asked
    for must be the flow that name refers to. The rule is real and nothing
    enforces it. Within hours, restaurant 15's static cart flow (`cart_flow_id`,
    which NO switch gates, the rung below v2 in the checkout ladder) was sending
    a published object whose JSON is not what this code builds — where a NULL
    column had correctly been falling through to the button cart.

    A null column is the RIGHT answer for a flow that cannot work. Adoption is
    an improvement only where the published object is what this code builds.
    """
    listing = cdn({"version": "7.0", "screens": [{"id": "SOMETHING_ELSE"}]})
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    with pytest.raises(OnboardingError) as caught:
        await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    message = str(caught.value)
    assert "not what this code builds" in message
    assert "bump NAME" in message, "the refusal must name the remedy"
    assert not any(c.get("files") for c in graph.calls), "and it changed nothing"


async def test_unreadable_published_json_is_adopted_and_said_so(
    provider, monkeypatch, caplog
):
    """⚠️ **"COULD NOT READ" IS NOT "DIFFERS", AND CONFLATING THEM WOULD UNDO
    §223.** A CDN hiccup, or a flow Meta lists no FLOW_JSON asset for, must not
    strand a tenant on the chat path again — that was the original outage, and
    `_flow_named` already answers True when it cannot ask, for the same reason.

    It is adopted, and the log says the JSON was UNREADABLE so the optimism is
    on the record rather than implied.
    """
    import logging

    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]},
        {"data": []},  # Meta lists no FLOW_JSON asset
    )
    monkeypatch.setattr(provider, "_request", graph)

    with caplog.at_level(logging.WARNING, logger="nokvo.onboarding.meta"):
        result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    assert "UNREADABLE" in caplog.text


async def test_a_second_tenant_on_the_same_waba_adopts_instead_of_updating(
    provider, monkeypatch, cdn
):
    """⚠️ **THE SECOND RESTAURANT ON AN EXISTING WABA HAD NEVER WORKED (§237).**

    Adoption was gated on `status == "PUBLISHED"` and everything else fell
    through to `POST /<id>/assets`. A WABA that already holds our flows — the
    normal case for a re-onboarding, and for any business that already has them
    — therefore took the update path, and Meta refused:

        POST 1664840652026418/assets failed HTTP 400: Updating attempt failed

    Restaurant 18 on 2026-10-14 got all seven columns NULL that way, on the same
    number and so the same WABA as the two tenants before it.

    The right question is the one this repository's own rule answers: the NAME
    IS THE VERSION, so a flow bearing our current name has by construction the
    JSON we build. Nothing needs updating and the publish status is beside the
    point — so a DRAFT bearing our name and our JSON is adopted too, and no
    `/assets` write is attempted.
    """
    listing = cdn(FLOW)
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "DRAFT"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001", "the existing object is ours; take its id"
    # ⚠️ THE METHOD, NOT THE PATH. `published_flow_json` GETs `/<id>/assets`
    # to find the JSON's download url, so the path appears either way — only a
    # POST to it is an overwrite.
    assert not any(
        c["method"] == "POST" and "assets" in c["path"] for c in graph.calls
    ), "it tried to overwrite a flow that already holds the right JSON"


async def test_a_drifted_draft_is_still_updated_in_place(
    provider, monkeypatch, cdn
):
    """⚠️ **§237 WIDENED WHICH STATES MAY BE ADOPTED, NOT WHETHER A DRIFTED FLOW
    MAY BE.** A DRAFT whose JSON disagrees with the code is the one case the
    update path exists for — it can be corrected in place, costs no new object,
    and nothing is live to disturb."""
    listing = cdn({"version": "7.0", "screens": [{"id": "SOMETHING_ELSE"}]})
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "DRAFT"}]},
        listing,
        {"id": "9001"},
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    assert any("assets" in c["path"] for c in graph.calls), (
        "a drifted draft is exactly what the update path is for"
    )


async def test_a_drifted_published_flow_is_still_refused(
    provider, monkeypatch, cdn
):
    """§225's rule survives §237: a PUBLISHED object whose JSON is not what this
    code builds cannot be corrected in place — the edit that would fix it
    demotes it — so it is refused and the remedy is a new object."""
    listing = cdn({"version": "7.0", "screens": [{"id": "SOMETHING_ELSE"}]})
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]}, listing
    )
    monkeypatch.setattr(provider, "_request", graph)

    with pytest.raises(OnboardingError) as caught:
        await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert "bump NAME" in str(caught.value)
