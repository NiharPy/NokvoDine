"""The multilingual routing matrix.

Every case here asserts the *routing contract*: given an intent, which model
handles it, and does that answer stay the same across six languages.

These run offline. They deliberately do not assert that the semantic classifier
picks the right intent from raw text — that is an accuracy question about a
model, and asserting it here would make the suite depend on Azure and go flaky.
Classifier accuracy is measured by `tests/eval/run_eval.py`, which hits the
real endpoints on demand. The split is intentional: this file must be fast,
offline and deterministic so it can gate every commit.
"""

from __future__ import annotations

import pytest

from app.router.exemplars import EXEMPLARS, coverage
from app.router.normalize import detect_language
from app.router.policy import decide
from app.router.schemas import Classification
from app.router.taxonomy import INTENT_COMPLEXITY, Complexity, Intent

CONFIDENT = 0.95


def _route(intent: Intent, config, language: str = "en", **kw):
    return decide(
        Classification(
            intent=intent,
            confidence=kw.pop("confidence", CONFIDENT),
            source="embedding",
            intents=kw.pop("intents", [intent]),
            constraint_count=kw.pop("constraint_count", 0),
            language=language,
        ),
        config,
    )


# ------------------------------------------------- the spec's worked examples
SPEC_EXAMPLES_BY_TIER = [
    ("What should I eat?", Intent.general_food_recommendation, Complexity.normal),
    (
        "I'm bored of everything I've ordered before. Look at my previous orders "
        "and suggest something completely different that I'd probably enjoy.",
        Intent.complex_personalized_recommendation,
        Complexity.complex,
    ),
    ("Add two chicken biryanis.", Intent.simple_cart_add, Complexity.simple),
    (
        "Find me something for 4 people, one vegetarian, one doesn't eat spicy "
        "food, and keep it below ₹1,500.",
        Intent.multi_constraint_recommendation,
        Complexity.normal,
    ),
    (
        "Find the best shawarma around me, compare the top options, consider my "
        "previous orders and recommend the one I'd most likely enjoy.",
        Intent.multi_restaurant_discovery,
        Complexity.complex,
    ),
    ("biryani ka price kya hai?", Intent.item_price, Complexity.simple),
    ("rendu chicken biryani add cheyyi", Intent.simple_cart_add, Complexity.simple),
    (
        "naku spicy kakunda something suggest cheyyi",
        Intent.general_food_recommendation,
        Complexity.normal,
    ),
]


@pytest.mark.parametrize("message,intent,tier", SPEC_EXAMPLES_BY_TIER)
def test_spec_examples_route_to_their_documented_tier(message, intent, tier, config):
    """The spec pins each example to a *tier*; which model serves that tier is
    a config decision, so the assertion follows config."""
    decision = _route(intent, config, language=detect_language(message))
    assert decision.model == config.tiers[tier], message


# --------------------------------------------- same intent, every language
LANGUAGES = ["en", "hi", "te", "hi-en", "te-en", "und"]

REPRESENTATIVE = [
    Intent.greeting,
    Intent.item_price,
    Intent.simple_cart_add,
    Intent.order_status,
    Intent.general_food_recommendation,
    Intent.multi_constraint_recommendation,
    Intent.reorder_request,
    Intent.complex_personalized_recommendation,
    Intent.multi_restaurant_discovery,
    Intent.complex_planning_request,
]


@pytest.mark.parametrize("intent", REPRESENTATIVE)
def test_model_is_identical_across_languages_with_no_measured_gap(intent, config):
    """The multilingual guarantee, stated precisely.

    Language must not move the model — *except* where `language_capability`
    records a measured failure (see `tests/eval/language_eval.py`). phi-4-mini
    is no longer in the lineup, so that entry is gone.

    So the invariant is not "every language routes identically"; it is "every
    language with no declared gap routes identically". Anything else would
    either forbid acting on real evidence, or let language quietly become a
    routing input.
    """
    declared = {
        lang for langs in config.language_capability.values() for lang in langs
    }
    unaffected = [lang for lang in LANGUAGES if lang not in declared]
    assert unaffected, "test is vacuous if every language has a declared gap"

    models = {lang: _route(intent, config, language=lang).model for lang in unaffected}
    assert len(set(models.values())) == 1, f"{intent} split by language: {models}"


@pytest.mark.parametrize("intent", REPRESENTATIVE)
def test_declared_gaps_escalate_and_never_downgrade(intent, config):
    """A measured gap may only ever move a message to a *more* capable model."""
    baseline = _route(intent, config, language="en")
    for lang in sorted(
        {lang for langs in config.language_capability.values() for lang in langs}
    ):
        got = _route(intent, config, language=lang)
        assert config.capability_of(got.model) >= config.capability_of(baseline.model), (
            f"{intent} in {lang} downgraded from {baseline.model} to {got.model}"
        )


# ------------------------------------------------------- tier sanity checks
# Expectations derive from `tiers` rather than naming models, so
# reassigning a tier in routing.json does not invalidate the suite. The
# invariant under test is "a confident intent goes to its tier's model", which
# holds whichever model that is.
@pytest.mark.parametrize("tier", list(Complexity))
def test_confident_intents_go_to_their_tier_model(tier, config):
    intents = [
        i
        for i, c in INTENT_COMPLEXITY.items()
        if c is tier and i is not Intent.unknown
    ]
    expected = config.tiers[tier]
    for intent in intents:
        assert _route(intent, config).model == expected, intent


def test_unknown_routes_where_config_says(config):
    """`unknown` follows its mapping — but that mapping should be the most
    capable model, since it means 'we could not classify this'.

    Asserted separately from the floor model because a *confident* unknown and
    a *low-confidence* anything are different paths, and only the latter is
    pinned to the configured floor.
    """
    assert _route(Intent.unknown, config).model == config.intent_routing[Intent.unknown]


# --------------------------------------------------------- ambiguity cases
@pytest.mark.parametrize("confidence", [0.0, 0.1, 0.3, 0.59])
def test_low_confidence_always_reaches_the_configured_floor(confidence, config):
    """Whatever the label says, low confidence goes to the floor model."""
    for intent in (Intent.greeting, Intent.item_price, Intent.simple_cart_add):
        assert (
            _route(intent, config, confidence=confidence).model
            == config.resolve_floor(config.thresholds.below_low)
        )


@pytest.mark.parametrize("confidence", [0.60, 0.7, 0.85])
def test_uncertain_simple_intents_move_up_a_rank(confidence, config):
    """Mid confidence moves exactly one rung up the CAPABILITY ladder.

    Capability, not tier position — that separation is what guarantees "unsure"
    always means "stronger model", whatever the tier assignment is.
    """
    simple_model = config.tiers[Complexity.simple]
    expected = config.escalate(simple_model, config.thresholds.mid_band_capability_steps)
    decision = _route(Intent.simple_cart_add, config, confidence=confidence)
    assert decision.model == expected


# -------------------------------------------------------- exemplar coverage
def test_every_routable_intent_has_exemplars():
    """An intent with no exemplars is unreachable by the semantic tiers.

    `unknown` is exempt on purpose — giving it a centroid would let it win by
    similarity instead of being the genuine no-match fallback.
    """
    missing = [
        intent.value
        for intent, count in coverage().items()
        if count == 0 and intent is not Intent.unknown
    ]
    assert not missing, f"intents with no exemplars: {missing}"


@pytest.mark.parametrize(
    "intent",
    [i for i in Intent if i is not Intent.unknown],
)
def test_exemplars_cover_more_than_one_script(intent):
    """Each intent needs non-Latin phrasings or it can only be matched in English."""
    texts = EXEMPLARS[intent]
    languages = {detect_language(t) for t in texts}
    assert languages - {"en", "und"}, (
        f"{intent.value} has only English exemplars — Hindi/Telugu messages "
        f"will not match it. Languages present: {languages}"
    )


def test_no_exemplar_is_duplicated_across_intents():
    """A string labelled two ways poisons both the cache and the kNN index."""
    from app.router.normalize import normalize

    seen: dict[str, Intent] = {}
    clashes: list[str] = []
    for intent, texts in EXEMPLARS.items():
        for text in texts:
            key = normalize(text)
            if key in seen and seen[key] is not intent:
                clashes.append(f"{key!r}: {seen[key].value} vs {intent.value}")
            seen[key] = intent
    assert not clashes, "duplicate exemplars: " + "; ".join(clashes)


# ------------------------------------------------- short / long / messy input
@pytest.mark.parametrize(
    "intent,text",
    [
        (Intent.greeting, "hi"),
        (Intent.simple_confirmation, "ok"),
        (Intent.item_price, "hw much is naan"),          # misspelling
        (Intent.simple_cart_add, "add 2 biriyani"),       # misspelling + digit
        (Intent.greeting, "yo"),                          # slang
        (Intent.simple_cart_add, "add two chicken biryanis " * 12),  # very long
    ],
)
def test_messy_input_still_produces_a_valid_decision(intent, text, config):
    decision = _route(intent, config, language=detect_language(text))
    assert decision.model in set(config.models)
    assert decision.complexity in set(Complexity)
