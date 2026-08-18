"""Config loading and validation.

The point of these: a misconfigured routing table must break at startup, not
quietly send traffic to the wrong model.
"""

from __future__ import annotations

import json

import pytest

from app.router.config import ConfigError, load_config
from app.router.taxonomy import Complexity, Intent


def test_shipped_config_loads_and_covers_every_intent(config):
    assert set(config.intent_routing) == set(Intent), (
        "routing.json must map every intent in the taxonomy"
    )
    assert set(config.tiers) == set(Complexity)


def test_every_mapped_model_exists(config):
    for intent, model in config.intent_routing.items():
        assert model in config.models, f"{intent} maps to unknown model {model}"


def test_capability_ranks_are_distinct_and_form_a_ladder(config):
    """capability_rank defines the escalation ladder; ties make it ambiguous."""
    ranks = [config.capability_of(m) for m in config.models]  # type: ignore[arg-type]
    assert len(set(ranks)) == len(ranks)
    # Walking up from the weakest must reach the strongest and stop there.
    weakest = config.model_at_capability(0)
    assert config.escalate(weakest, len(ranks) - 1) == config.strongest_model()
    assert config.escalate(config.strongest_model(), 5) == config.strongest_model()


def test_tiers_and_capability_are_independent(config):
    """The whole point of the split: any tier assignment must be legal, and
    escalation must still walk capability order."""
    for tier_model in config.tiers.values():
        assert tier_model in config.models
    # A tier may be served by any model, including the strongest.
    ladder = [config.model_at_capability(i) for i in range(len(config.models))]
    assert ladder[0] != ladder[-1]


def test_deployments_point_at_real_azure_deployment_names(config):
    """Guards the config/infrastructure seam.

    These strings are what the caller will send to Azure. A typo here fails at
    inference time with a 404 that looks like a model problem.
    """
    assert config.deployment_for("mistral-small") == "mistral-small"  # type: ignore[arg-type]
    assert config.deployment_for("deepseek-flash") == "deepseek-v4-flash"  # type: ignore[arg-type]
    assert config.deployment_for("nano") == "gpt-5-4-nano"  # type: ignore[arg-type]


def test_rank_clamps_past_the_top(config):
    assert config.model_at_capability(99) == config.strongest_model()
    assert config.model_at_capability(-5) == config.model_at_capability(0)


# ------------------------------------------------------------- rejections
def _write(tmp_path, mutate):
    base = json.loads((__import__("app.router.config", fromlist=["x"]).DEFAULT_PATH).read_text())
    base = {k: v for k, v in base.items() if k != "_comment"}
    mutate(base)
    path = tmp_path / "routing.json"
    path.write_text(json.dumps(base))
    return path


def test_unknown_intent_is_rejected(tmp_path):
    path = _write(tmp_path, lambda c: c["intent_routing"].update({"not_an_intent": "phi-4-mini"}))
    with pytest.raises(ConfigError, match="unknown intents"):
        load_config(path)


def test_missing_intent_is_rejected(tmp_path):
    path = _write(tmp_path, lambda c: c["intent_routing"].pop("item_price"))
    with pytest.raises(ConfigError, match="missing intents"):
        load_config(path)


def test_unknown_model_is_rejected(tmp_path):
    path = _write(tmp_path, lambda c: c["intent_routing"].update({"item_price": "gpt-9"}))
    with pytest.raises(ConfigError, match="not in `models`"):
        load_config(path)


def test_inverted_thresholds_are_rejected(tmp_path):
    path = _write(tmp_path, lambda c: c["thresholds"].update({"high": 0.4, "low": 0.9}))
    with pytest.raises(ConfigError, match="low <= high"):
        load_config(path)


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.json")


def test_malformed_json_is_rejected(tmp_path):
    path = tmp_path / "routing.json"
    path.write_text("{not json")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_config(path)


# ------------------------------------------- the reconfiguration guarantee
def test_intent_can_be_repointed_without_touching_code(tmp_path):
    """The spec's core config requirement, proven rather than asserted."""
    path = _write(
        tmp_path, lambda c: c["intent_routing"].update({"item_price": "deepseek-flash"})
    )
    reconfigured = load_config(path)

    from app.router.policy import decide
    from app.router.schemas import Classification

    decision = decide(
        Classification(
            intent=Intent.item_price, confidence=0.99, source="embedding",
            intents=[Intent.item_price],
        ),
        reconfigured,
    )
    assert decision.model == "deepseek-flash"


def test_every_model_declares_how_it_must_be_called(config):
    """`max_tokens` vs `max_completion_tokens` is a per-deployment fact.

    The gpt-5 family rejects `max_tokens` and `temperature` with HTTP 400. The
    classifier knew that for its own call and the Dispatcher did not, so nano —
    the complex tier, and the top of the capability ladder with no rung above
    it — could not answer at all. Asserting the flags exist keeps the knowledge
    in config rather than in whichever module last hit the error.
    """
    for name in config.models:
        assert isinstance(config.uses_max_completion_tokens(name), bool)
        assert isinstance(config.supports_temperature(name), bool)


def test_the_gpt5_deployment_is_flagged(config):
    for name, spec in config.models.items():
        if "gpt-5" in spec["deployment"]:
            assert config.uses_max_completion_tokens(name), (
                f"{name} is a gpt-5 deployment and must not be sent max_tokens"
            )
            assert not config.supports_temperature(name)
