"""Policy layer: confidence banding, multi-intent escalation, failure modes.

Pure functions, no network. These are the tests that must never be flaky —
they encode the rules the spec actually specifies.
"""

from __future__ import annotations

import pytest

from app.router.policy import complexity_score, decide, failure_decision
from app.router.taxonomy import Complexity, Intent


# ------------------------------------------------------------ confidence bands
@pytest.mark.parametrize(
    "intent",
    [
        Intent.simple_cart_add,
        Intent.item_price,
        Intent.general_food_recommendation,
        Intent.multi_constraint_recommendation,
        Intent.multi_restaurant_discovery,
        Intent.complex_personalized_recommendation,
    ],
)
def test_high_confidence_uses_mapped_model(intent, config, make_classification):
    decision = decide(make_classification(intent, confidence=0.95), config)
    assert decision.model == config.model_for_intent(intent)
    assert decision.escalation_reason is None


@pytest.mark.parametrize(
    "intent",
    [
        Intent.simple_cart_add,
        Intent.general_food_recommendation,
        # Already top rank — escalation has nowhere to go and must not error.
        Intent.multi_restaurant_discovery,
    ],
)
def test_mid_confidence_escalates_one_capability_step(intent, config, make_classification):
    """Mid confidence moves one rung UP the capability ladder.

    Asserted against the ladder, not tiers — that separation is the point.
    """
    decision = decide(make_classification(intent, confidence=0.72), config)
    mapped = config.model_for_intent(intent)
    expected = config.escalate(mapped, config.thresholds.mid_band_capability_steps)
    assert decision.model == expected
    assert "capability" in (decision.escalation_reason or "")


@pytest.mark.parametrize("intent", [Intent.greeting, Intent.item_price, Intent.general_food_recommendation])
def test_low_confidence_goes_to_floor_model(intent, config, make_classification):
    """Below `low`, route to the floor — by default the strongest model."""
    decision = decide(make_classification(intent, confidence=0.41), config)
    assert decision.model == config.resolve_floor(config.thresholds.below_low)
    assert decision.model == config.strongest_model(), (
        "default floor is max_capability, so it must be the strongest model"
    )
    # `complexity` now describes the REQUEST, so it stays the intent's own tier
    # even when escalation moves the model. One meaning everywhere.
    from app.router.taxonomy import INTENT_COMPLEXITY
    assert decision.complexity is INTENT_COMPLEXITY[intent]


def test_band_boundaries_are_inclusive_of_escalation(config, make_classification):
    """Exactly `high` must still escalate; just above must not.

    The spec's bands touch at 0.85, so which side owns the boundary has to be
    pinned down or it drifts.
    """
    mapped = config.model_for_intent(Intent.item_price)
    at_high = decide(make_classification(Intent.item_price, confidence=0.85), config)
    just_over = decide(make_classification(Intent.item_price, confidence=0.8501), config)
    assert config.capability_of(at_high.model) == config.capability_of(mapped) + 1
    assert just_over.model == mapped


def test_low_boundary(config, make_classification):
    mapped = config.model_for_intent(Intent.item_price)
    at_low = decide(make_classification(Intent.item_price, confidence=0.60), config)
    just_under = decide(make_classification(Intent.item_price, confidence=0.5999), config)
    assert config.capability_of(at_low.model) == config.capability_of(mapped) + 1  # in band
    assert just_under.model == config.resolve_floor(config.thresholds.below_low)       # below band


def test_thresholds_are_configurable(config, make_classification):
    """A named floor overrides max_capability."""
    weakest = config.model_at_capability(0)
    strict = config.__class__(
        **{**config.__dict__, "thresholds": config.thresholds.__class__(
            high=0.99, low=0.9, mid_band_capability_steps=1, below_low=weakest
        )}
    )
    decision = decide(make_classification(Intent.item_price, confidence=0.5), strict)
    assert decision.model == weakest, "an explicit below_low must be honoured"


def test_escalation_always_increases_capability(config, make_classification):
    """The invariant the tier/capability split exists to guarantee.

    For every intent and every confidence, the chosen model is never LESS
    capable than the intent's own tier model. Before the split this could fail
    whenever tiers were not assigned in capability order.
    """
    for intent in Intent:
        mapped_capability = config.capability_of(config.model_for_intent(intent))
        for confidence in (0.1, 0.42, 0.6, 0.72, 0.85, 0.95):
            decision = decide(
                make_classification(intent, confidence=confidence), config
            )
            assert config.capability_of(decision.model) >= mapped_capability, (
                f"{intent} @ {confidence} downgraded to {decision.model}"
            )


# ------------------------------------------------------------- multi-intent
def test_single_intent_no_constraints_does_not_escalate(config, make_classification):
    decision = decide(
        make_classification(Intent.simple_cart_add, confidence=0.95), config
    )
    assert decision.model == config.model_for_intent(Intent.simple_cart_add)


def test_multi_intent_does_not_automatically_max_out(config, make_classification):
    """The spec's worked example.

    'best biryani under 500, add two, what did I order last time' is three
    intents plus a budget — real breadth, but its own tier can handle it. It
    must NOT jump a rank just because it is multi-intent.
    """
    decision = decide(
        make_classification(
            Intent.dish_recommendation,
            confidence=0.9,
            intents=[
                Intent.dish_recommendation,
                Intent.simple_cart_add,
                Intent.previous_order_reference,
            ],
            constraint_count=1,
        ),
        config,
    )
    assert decision.model == config.model_for_intent(Intent.dish_recommendation)


def test_enough_breadth_does_escalate(config, make_classification):
    decision = decide(
        make_classification(
            Intent.dish_recommendation,
            confidence=0.95,
            intents=[
                Intent.dish_recommendation,
                Intent.simple_cart_add,
                Intent.previous_order_reference,
                Intent.order_modification,
            ],
            constraint_count=4,
        ),
        config,
    )
    mapped = config.model_for_intent(Intent.dish_recommendation)
    assert config.capability_of(decision.model) > config.capability_of(mapped)
    assert "multi-intent" in (decision.escalation_reason or "")


def test_escalations_do_not_stack(config, make_classification):
    """Mid confidence AND heavy multi-intent on a simple base is still one step.

    Stacking would send a mildly-uncertain busy message two tiers up on a
    technicality.
    """
    decision = decide(
        make_classification(
            Intent.simple_cart_add,
            confidence=0.7,
            intents=[Intent.simple_cart_add, Intent.item_price, Intent.menu_lookup],
            constraint_count=3,
        ),
        config,
    )
    simple_rank = config.capability_of(config.model_for_intent(Intent.simple_cart_add))
    assert config.capability_of(decision.model) == simple_rank + 1, "one step, not two"


def test_complexity_score_rises_with_breadth(config):
    single = complexity_score([Intent.simple_cart_add], 0, config)
    wider = complexity_score(
        [Intent.simple_cart_add, Intent.item_price], 2, config
    )
    assert wider > single


def test_complexity_score_ignores_duplicate_intents(config):
    once = complexity_score([Intent.item_price], 0, config)
    twice = complexity_score([Intent.item_price, Intent.item_price], 0, config)
    assert once == twice


# ------------------------------------------------------------------ language
@pytest.mark.parametrize("language", ["en", "hi", "te", "hi-en", "te-en", "und"])
def test_language_alone_never_changes_the_model(language, config, make_classification):
    """Same intent, same model in any language — unless measurement says otherwise.

    `language_capability` records languages a model demonstrably cannot handle
    (see tests/eval/language_eval.py). Those escalate; everything else must
    route identically regardless of language.
    """
    decision = decide(
        make_classification(Intent.item_price, confidence=0.95, language=language),
        config,
    )
    assert decision.language == language

    mapped = config.model_for_intent(Intent.item_price)
    if language in config.language_capability.get(mapped, frozenset()):
        # A declared gap may only ever move up a rank, never down.
        assert config.capability_of(decision.model) > config.capability_of(mapped)
    else:
        assert decision.model == mapped


def test_declared_language_gap_does_escalate(config, make_classification):
    simple_model = config.tiers[Complexity.simple]
    weakened = config.__class__(
        **{**config.__dict__, "language_capability": {simple_model: frozenset({"te"})}}
    )
    decision = decide(
        make_classification(Intent.item_price, confidence=0.95, language="te"), weakened
    )
    assert config.capability_of(decision.model) > config.capability_of(simple_model)
    assert "insufficient" in (decision.escalation_reason or "")


# ------------------------------------------------------------------- failure
def test_failure_decision_is_safe_and_labelled(config):
    decision = failure_decision(config)
    assert decision.model == config.resolve_floor(config.on_classifier_failure)
    assert decision.intent is Intent.unknown
    assert decision.source == "failure"
    assert decision.confidence == 0.0


# ------------------------------------------------------------------ contract
def test_contract_shape_is_exactly_four_fields(config, make_classification):
    contract = decide(
        make_classification(Intent.general_food_recommendation, confidence=0.94), config
    ).as_contract()

    assert set(contract) == {"intent", "model", "confidence", "complexity"}
    assert contract["intent"] == "general_food_recommendation"
    assert contract["model"] == config.model_for_intent(Intent.general_food_recommendation)
    assert contract["complexity"] == "normal"
    assert 0.0 <= contract["confidence"] <= 1.0


def test_every_decision_model_is_an_allowed_name(config, make_classification):
    allowed = set(config.models)
    for intent in Intent:
        for confidence in (0.3, 0.7, 0.99):
            decision = decide(make_classification(intent, confidence=confidence), config)
            assert decision.model in allowed
            assert decision.complexity.value in {"simple", "normal", "complex"}
