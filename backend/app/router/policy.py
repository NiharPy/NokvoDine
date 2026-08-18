"""Routing policy: a Classification in, a RoutingDecision out.

Pure and synchronous — no I/O, no clock, no randomness. Everything expensive
and uncertain happens in the classifiers; this module is the part that must be
auditable and is exhaustively unit-tested.

Two concepts, kept strictly apart:

  * **intent complexity** (simple/normal/complex) selects a model via `tiers`.
    This is a product and cost decision, and any assignment is legal.
  * **capability_rank** orders models weakest to strongest and defines the
    escalation ladder. Escalating always means "use a stronger model", no
    matter how tiers are assigned.

Mixing them is the bug this module previously had: escalation walked the tier
ordering, so with an unconventional tier assignment an *uncertain* message
could be "escalated" onto a weaker model.

Rules apply in a fixed order:

  1. below `low` confidence      → the floor (strongest by default), stop
  2. multi-intent breadth        → maybe +1 capability
  3. confidence in [low, high]   → +mid_band_capability_steps
  4. language capability gap     → +1 capability

2, 3 and 4 each contribute at most one step and are combined by taking the
*highest capability* result, not by summing. Stacking would send a
mildly-uncertain bilingual multi-intent message to the strongest model on three
separate technicalities.
"""

from __future__ import annotations

from app.router.config import RouterConfig, get_config
from app.router.schemas import Classification, ModelName, RoutingDecision
from app.router.taxonomy import INTENT_COMPLEXITY, Complexity, Intent, complexity_rank


def complexity_score(
    intents: list[Intent], constraint_count: int, config: RouterConfig
) -> float:
    """How hard is this message overall?

    Base is the rank of the hardest intent present (simple 0, normal 1,
    complex 2). Extra intents and extra constraints add fractional weight, so
    several simple intents can add up to a normal-tier message without any one
    of them being normal.
    """
    if not intents:
        return 0.0

    # Complexity tiers, NOT model capability. These are different axes.
    base = max(complexity_rank(INTENT_COMPLEXITY[i]) for i in intents)
    extras = max(0, len(set(intents)) - 1)

    return (
        float(base)
        + extras * config.multi_intent.extra_intent_weight
        + max(0, constraint_count) * config.multi_intent.constraint_weight
    )


def _multi_intent_steps(
    classification: Classification, config: RouterConfig
) -> tuple[int, str | None]:
    """Escalation steps earned by breadth of the request."""
    intents = classification.intents or [classification.intent]
    if len(set(intents)) <= 1 and classification.constraint_count == 0:
        return 0, None

    score = complexity_score(intents, classification.constraint_count, config)
    base = float(max(complexity_rank(INTENT_COMPLEXITY[i]) for i in intents))

    # Escalate on how far the message rises *above* its hardest single intent.
    # Using the absolute score would escalate every complex-tier message again.
    if score - base >= config.multi_intent.escalate_at:
        return (
            config.multi_intent.max_escalation_steps,
            f"multi-intent score {score:.2f} (base {base:.0f}, "
            f"{len(set(intents))} intents, {classification.constraint_count} constraints)",
        )
    return 0, None


def _language_steps(
    model: ModelName, language: str, config: RouterConfig
) -> tuple[int, str | None]:
    """Escalate only if the chosen model is declared weak in this language.

    Empty by default. Language must not otherwise influence the model — the
    same intent in Telugu and English routes identically.
    """
    weak = config.language_capability.get(model, frozenset())
    if language in weak:
        return 1, f"{model} declared insufficient for language '{language}'"
    return 0, None


def decide(
    classification: Classification, config: RouterConfig | None = None
) -> RoutingDecision:
    cfg = config or get_config()
    th = cfg.thresholds

    intent = classification.intent
    complexity = INTENT_COMPLEXITY[intent]
    intents = classification.intents or [intent]

    # -- 1. no confidence at all: don't reason on top of a bad label ----
    if classification.confidence < th.low:
        floor = cfg.resolve_floor(th.below_low)
        return RoutingDecision(
            intent=intent,
            model=floor,
            confidence=classification.confidence,
            # Complexity describes the *request*, not the model that ends up
            # serving it. Keeping it as the classified intent's tier means the
            # field has one meaning everywhere, even when escalation moves the
            # model. `escalation_reason` explains any divergence.
            complexity=complexity,
            source=classification.source,
            language=classification.language,
            intents=intents,
            constraint_count=classification.constraint_count,
            escalation_reason=(
                f"confidence {classification.confidence:.2f} < {th.low} "
                f"→ floor ({floor})"
            ),
        )

    mapped = cfg.model_for_intent(intent)
    base_capability = cfg.capability_of(mapped)
    reasons: list[str] = []
    # Candidates are CAPABILITY ranks, never tier positions.
    candidates = [base_capability]

    # -- 2. breadth of request ------------------------------------------
    steps, why = _multi_intent_steps(classification, cfg)
    if steps:
        candidates.append(base_capability + steps)
        if why:
            reasons.append(why)

    # -- 3. middling confidence -----------------------------------------
    if classification.confidence <= th.high:
        bump = th.mid_band_capability_steps
        candidates.append(base_capability + bump)
        reasons.append(
            f"confidence {classification.confidence:.2f} in [{th.low}, {th.high}] "
            f"→ +{bump} capability"
        )

    # Strongest single escalation wins; they do not stack.
    model = cfg.model_at_capability(max(candidates))

    # -- 4. language capability, judged against the model we landed on --
    lang_steps, lang_why = _language_steps(model, classification.language, cfg)
    if lang_steps:
        model = cfg.escalate(model, lang_steps)
        if lang_why:
            reasons.append(lang_why)

    return RoutingDecision(
        intent=intent,
        model=model,
        confidence=classification.confidence,
        # The request's own complexity — see the note in rule 1.
        complexity=complexity,
        source=classification.source,
        language=classification.language,
        intents=intents,
        constraint_count=classification.constraint_count,
        escalation_reason="; ".join(reasons) or None,
    )


def failure_decision(
    config: RouterConfig | None = None, language: str = "und"
) -> RoutingDecision:
    """Every classifier tier failed. Not the same as low confidence."""
    cfg = config or get_config()
    return RoutingDecision(
        intent=Intent.unknown,
        model=cfg.resolve_floor(cfg.on_classifier_failure),
        confidence=cfg.failure_confidence,
        complexity=Complexity.complex,
        source="failure",
        language=language,
        intents=[Intent.unknown],
        escalation_reason="all classifier tiers failed",
    )
