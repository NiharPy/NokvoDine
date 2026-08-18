"""Tier orchestration: which classifier wins, and what happens when one dies."""

from __future__ import annotations

import pytest

from app.router.schemas import Classification
from app.router.service import IntentRouter
from app.router.taxonomy import Intent
from tests.conftest import BrokenClassifier, ScriptedClassifier


def _router(config, fastpath=None, embedding=None, llm=None) -> IntentRouter:
    return IntentRouter(
        config=config,
        fastpath=fastpath or ScriptedClassifier("fastpath", None),
        embedding=embedding or ScriptedClassifier("embedding", None),
        llm=llm or ScriptedClassifier("llm", None),
    )


def _classification(intent, confidence, source, **kw) -> Classification:
    return Classification(
        intent=intent,
        confidence=confidence,
        source=source,
        intents=kw.pop("intents", [intent]),
        **kw,
    )


async def test_fastpath_short_circuits(config):
    """An exact exemplar match is a human label — don't spend a model call."""
    fast = ScriptedClassifier(
        "fastpath", _classification(Intent.greeting, 0.99, "fastpath")
    )
    llm = ScriptedClassifier(
        "llm", _classification(Intent.complex_planning_request, 0.99, "llm")
    )
    decision = await _router(config, fastpath=fast, llm=llm).route("hi")

    assert decision.source == "fastpath"
    assert decision.model == config.model_for_intent(Intent.greeting)


async def test_embedding_answer_stands_when_confident(config):
    emb = ScriptedClassifier(
        "embedding", _classification(Intent.item_price, 0.97, "embedding")
    )
    llm = ScriptedClassifier(
        "llm", _classification(Intent.complex_reasoning_request, 0.99, "llm")
    )
    decision = await _router(config, embedding=emb, llm=llm).route("how much is naan")

    assert decision.source == "embedding"
    assert decision.model == config.model_for_intent(Intent.item_price)


async def test_llm_decides_when_the_cache_abstains(config):
    """The inverted architecture: an abstaining cache defers to the authority.

    A real EmbeddingClassifier returns None below its similarity floor or when
    its gate fails — abstention, not a weak guess. That is what routes the
    message to the LLM.
    """
    abstaining = ScriptedClassifier("embedding", None)
    llm = ScriptedClassifier(
        "llm", _classification(Intent.dish_recommendation, 0.93, "llm")
    )
    decision = await _router(config, embedding=abstaining, llm=llm).route(
        "hmm whats nice here"
    )

    assert decision.source == "llm"
    assert decision.model == config.model_for_intent(Intent.dish_recommendation)


async def test_cache_hit_short_circuits_the_llm(config):
    """A cache hit means the gate already passed, so no LLM call is spent."""
    cached = ScriptedClassifier(
        "embedding", _classification(Intent.menu_lookup, 0.97, "embedding")
    )
    llm = ScriptedClassifier(
        "llm", _classification(Intent.dish_recommendation, 0.99, "llm")
    )
    decision = await _router(config, embedding=cached, llm=llm).route("send menu")

    assert decision.source == "embedding"


def test_llm_unknown_is_no_longer_overridden_by_the_cache(config):
    """D1 regression guard, tested at the reconciliation boundary.

    The old rule discarded every `unknown` in favour of a nearest neighbour,
    which made rejection unreachable — 0 of 1500 benchmark predictions.

    Asserted against `_reconcile` rather than through `route()` on purpose: a
    cache HIT legitimately short-circuits the LLM by design, so the router path
    cannot isolate this. In production the cache abstains on a context-dependent
    message because nothing is within 0.95 similarity of it.
    """
    cached = _classification(Intent.reorder_request, 0.97, "embedding")
    verdict = _classification(Intent.unknown, 0.85, "llm")

    result = IntentRouter._reconcile(cached, verdict)
    assert result.intent is Intent.unknown, "unknown must survive reconciliation"

    from app.router.policy import decide
    assert decide(result, config).model == config.strongest_model()


def test_cache_only_answers_within_its_gate(config):
    """The gate, not the router, is what keeps the cache honest.

    High-risk intents are excluded outright, however similar the phrasing: a
    wrong cart or price call is a transaction error, not an annoyance.
    """
    required = config.llm_required()
    assert "simple_cart_add" in required
    assert "item_price" in required
    assert "item_availability" in required
    assert "ambiguous_multi_intent_request" in required
    # Low-risk informational intents may still be cached.
    assert "restaurant_hours" not in required
    assert "greeting" not in required


async def test_secondary_intents_survive_to_the_decision(config):
    """Multi-intent fix: compound messages keep primary + secondary."""
    llm = ScriptedClassifier(
        "llm",
        _classification(
            Intent.multi_constraint_recommendation, 0.9, "llm",
            intents=[
                Intent.multi_constraint_recommendation,
                Intent.simple_cart_add,
            ],
            constraint_count=1,
        ),
    )
    decision = await _router(
        config, embedding=ScriptedClassifier("embedding", None), llm=llm
    ).route("show me something under 400 and add two if i like it")

    assert decision.intent is Intent.multi_constraint_recommendation
    assert Intent.simple_cart_add in decision.intents


async def test_llm_runs_on_suspected_multi_intent_even_when_embedding_is_confident(config):
    """kNN returns one intent by construction, so it cannot see the second ask."""
    emb = ScriptedClassifier(
        "embedding", _classification(Intent.dish_recommendation, 0.99, "embedding")
    )
    llm = ScriptedClassifier(
        "llm",
        _classification(
            Intent.dish_recommendation,
            0.9,
            "llm",
            intents=[
                Intent.dish_recommendation,
                Intent.simple_cart_add,
                Intent.previous_order_reference,
            ],
            constraint_count=1,
        ),
    )
    decision = await _router(config, embedding=emb, llm=llm).route(
        "show me the best biryani under 500, add two to my cart and tell me "
        "which one I ordered last time"
    )

    assert decision.source == "llm"
    assert len(decision.intents) == 3


async def test_broken_embedding_falls_through_to_llm(config):
    llm = ScriptedClassifier("llm", _classification(Intent.item_price, 0.95, "llm"))
    decision = await _router(
        config, embedding=BrokenClassifier("embedding"), llm=llm
    ).route("price of naan")

    assert decision.source == "llm"
    assert decision.model == config.model_for_intent(Intent.item_price)


async def test_every_tier_broken_still_returns_a_decision(config):
    """A model outage must not become a total outage."""
    decision = await IntentRouter(
        config=config,
        fastpath=BrokenClassifier("fastpath"),
        embedding=BrokenClassifier("embedding"),
        llm=BrokenClassifier("llm"),
    ).route("anything at all")

    assert decision.source == "failure"
    assert decision.model == config.resolve_floor(config.on_classifier_failure)
    assert decision.intent is Intent.unknown


async def test_empty_message_is_handled_not_raised(config):
    decision = await _router(config).route("   ")
    assert decision.source == "failure"
    assert decision.escalation_reason == "empty message"


async def test_surface_constraints_are_merged_in(config):
    """The LLM may under-count constraints; regex findings top it up."""
    emb = ScriptedClassifier(
        "embedding",
        _classification(Intent.multi_constraint_recommendation, 0.95, "embedding"),
    )
    decision = await _router(config, embedding=emb).route(
        "something for 4 people, one vegetarian, not spicy, under 1500 tonight"
    )
    assert decision.constraint_count >= 4


async def test_language_is_recorded_on_the_decision(config):
    emb = ScriptedClassifier(
        "embedding", _classification(Intent.item_price, 0.95, "embedding")
    )
    decision = await _router(config, embedding=emb).route("biryani ka price kya hai")
    assert decision.language == "hi-en"


async def test_latency_is_measured(config):
    emb = ScriptedClassifier(
        "embedding", _classification(Intent.greeting, 0.95, "embedding")
    )
    decision = await _router(config, embedding=emb).route("hello")
    assert decision.latency_ms is not None and decision.latency_ms >= 0
