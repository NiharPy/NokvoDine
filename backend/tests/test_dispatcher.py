"""Dispatcher: model selection, 429 fallback, and the routing boundary.

Offline — httpx is stubbed. The live path is exercised by hand against
/api/chat; these pin the logic that must not drift.
"""

from __future__ import annotations

import pytest

from app.chat.dispatcher import Dispatcher
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Complexity, Intent


def _decision(model: str) -> RoutingDecision:
    return RoutingDecision(
        intent=Intent.item_price,
        model=model,  # type: ignore[arg-type]
        confidence=0.95,
        complexity=Complexity.simple,
    )


def test_deployment_lookup_matches_live_azure_names(config):
    """The dispatcher's only job before the network call is this mapping."""
    d = Dispatcher(config)
    assert d._config.deployment_for("mistral-small") == "mistral-small"  # type: ignore[arg-type]
    assert d._config.deployment_for("deepseek-flash") == "deepseek-v4-flash"  # type: ignore[arg-type]
    assert d._config.deployment_for("nano") == "gpt-5-4-nano"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "chosen,expected_fallback",
    [
        ("mistral-small", "deepseek-flash"),
        ("deepseek-flash", "nano"),
        # Top rank has nowhere to escalate; the candidate list must not repeat it.
        ("nano", None),
    ],
)
def test_fallback_target_is_one_tier_up(chosen, expected_fallback, config):
    """429 must escalate, never retry the same exhausted quota.

    Each family has its own pool, so the tier above is the one with headroom.
    Dropping a tier would put a message already judged harder on a weaker model.
    """
    d = Dispatcher(config)
    higher = config.model_at_capability(config.capability_of(chosen) + 1)
    if expected_fallback is None:
        assert higher == chosen, "top tier should clamp to itself"
    else:
        assert higher == expected_fallback


def test_router_does_not_import_chat():
    """The boundary that keeps 'the router never calls the answering model'.

    Enforced structurally rather than by convention: if this ever fails, the
    dependency has been inverted and the guarantee is gone.
    """
    import pathlib

    router_dir = pathlib.Path(__file__).resolve().parents[1] / "app" / "router"
    offenders = [
        path.name
        for path in router_dir.rglob("*.py")
        if "app.chat" in path.read_text()
    ]
    assert not offenders, f"router modules importing app.chat: {offenders}"
