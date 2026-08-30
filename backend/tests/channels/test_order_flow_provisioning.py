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
    provider, monkeypatch
):
    """Idempotent by NAME. Matching on a stored id would create a second flow
    called the same thing every time a WABA was replaced.
    """
    graph = _Graph(
        {"data": [{"id": "9001", "name": NAME, "status": "DRAFT"}]},
        {"success": True, "validation_errors": []},
    )
    monkeypatch.setattr(provider, "_request", graph)

    result = await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert result["id"] == "9001"
    assert len(graph.calls) == 2  # listed, updated — never created

    updated = graph.calls[1]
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


async def test_a_published_flow_is_refused_rather_than_attempted(
    provider, monkeypatch
):
    """Meta rejects the update anyway; swallowing that would leave the tenant on
    an old layout while reporting success."""
    graph = _Graph({"data": [{"id": "9001", "name": NAME, "status": "PUBLISHED"}]})
    monkeypatch.setattr(provider, "_request", graph)

    with pytest.raises(OnboardingError) as caught:
        await provider.ensure_order_flow(WABA, TOKEN, NAME, FLOW)

    assert "PUBLISHED" in str(caught.value)
    assert len(graph.calls) == 1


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
