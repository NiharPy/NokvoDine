"""Orchestrates the classifier tiers and applies the routing policy.

ROLES INVERTED 2026-08-17, after the 1500-case benchmark measured the embedding
tier answering 85.2% of traffic at 45% unseen accuracy. It was doing exemplar
retrieval and calling it intent classification.

  fastpath        exact match on a human-labelled exemplar → accept
  embedding_cache near-certain AND low-risk → accept, else stand aside
  llm             gpt-5.4-nano → the intent authority

The LLM now decides what the customer means. The embedding tier is a cache that
must earn the right to answer: high similarity, clear margin, matching language,
and never a transactional intent. Everything it declines goes to the LLM.

That is a deliberate cost trade. The old order was cheap and wrong; this one
spends a nano call on most messages, which its 5000-unit quota can absorb.

A tier that raises is logged and skipped. If every tier fails the caller still
gets a decision — `failure_decision()` — because a router that raises turns a
model outage into a total outage.
"""

from __future__ import annotations

import asyncio
import logging
import time

from app.router.classifiers.embedding import EmbeddingClassifier
from app.router.classifiers.fastpath import FastPathClassifier
from app.router.classifiers.llm import LLMClassifier
from app.router.config import RouterConfig, get_config
from app.router.normalize import count_constraints, detect_language, looks_multi_intent
from app.router.policy import decide, failure_decision
from app.router.schemas import Classification, RoutingDecision

# A wall-clock ceiling on the whole classification step.
#
# The tiers already degrade correctly — `_safe` swallows a broken one and
# `failure_decision` covers all of them failing — but nothing bounded how LONG
# they were allowed to take to fail. With DNS down, the LLM tier's own 20s
# httpx timeout is what decides, and the diner waits the full 20s for a verdict
# that was never coming.
#
# 8s sits well above a healthy call (~2.5-3.5s p50, measured) and well below
# the point where a diner concludes the thing is broken. Exceeding it is not an
# error: routing falls back to `failure_decision`, which is the same outcome as
# every tier failing, reached sooner.
ROUTE_BUDGET_SECONDS = 8.0

log = logging.getLogger("nokvo.router")


class IntentRouter:
    """Stateless per call; holds the embedding index between calls.

    Build one and reuse it. Constructing per request would rebuild or reload
    the index every time.
    """

    def __init__(
        self,
        config: RouterConfig | None = None,
        fastpath: FastPathClassifier | None = None,
        embedding: EmbeddingClassifier | None = None,
        llm: LLMClassifier | None = None,
    ) -> None:
        self._config = config or get_config()
        settings = self._config.classifier

        self._fastpath = (
            fastpath
            if fastpath is not None
            else FastPathClassifier()
            if settings.get("fastpath_enabled", True)
            else None
        )
        self._embedding = (
            embedding
            if embedding is not None
            else EmbeddingClassifier()
            if settings.get("embedding_enabled", True)
            else None
        )
        self._llm = (
            llm
            if llm is not None
            else LLMClassifier()
            if settings.get("llm_enabled", True)
            else None
        )

        # Retained only so a cache hit on a *non*-high-risk intent can still be
        # second-guessed when it looks compound. The cache gate itself lives in
        # EmbeddingClassifier.
        self._llm_on_multi = bool(
            settings.get("llm_escalation", {}).get("on_suspected_multi_intent", True)
        )

    async def route(self, message: str) -> RoutingDecision:
        started = time.perf_counter()
        cfg = self._config

        text = (message or "").strip()
        if not text:
            # An empty message is a real thing to receive and not an error.
            decision = failure_decision(cfg, language="und")
            return decision.model_copy(
                update={
                    "escalation_reason": "empty message",
                    "latency_ms": _elapsed(started),
                }
            )

        language = detect_language(text)
        constraints = count_constraints(text)
        multi = looks_multi_intent(text)

        try:
            classification = await asyncio.wait_for(
                self._classify(text, language, multi),
                timeout=ROUTE_BUDGET_SECONDS,
            )
        except TimeoutError:
            log.warning(
                "routing exceeded its %.1fs budget; falling back to %s",
                ROUTE_BUDGET_SECONDS,
                "failure_decision",
            )
            classification = None

        if classification is None:
            decision = failure_decision(cfg, language=language)
            return decision.model_copy(update={"latency_ms": _elapsed(started)})

        # Surface-derived constraint count is authoritative unless the LLM tier
        # found more — it can read constraints that regexes cannot.
        #
        # "und" counts as unset, not as an answer: a classifier that simply
        # didn't fill the field must not shadow the detected language, and a
        # plain `or` would let it because "und" is truthy.
        reported = classification.language
        merged = classification.model_copy(
            update={
                "constraint_count": max(classification.constraint_count, constraints),
                "language": reported if reported not in ("", "und") else language,
            }
        )

        decision = decide(merged, cfg)
        return decision.model_copy(update={"latency_ms": _elapsed(started)})

    # ------------------------------------------------------------- internals
    async def _classify(
        self, text: str, language: str, multi: bool
    ) -> Classification | None:
        if self._fastpath is not None:
            hit = await _safe(self._fastpath, text, language)
            # An exact exemplar match is a human label on the whole message;
            # nothing downstream improves on it, and it costs nothing.
            if hit is not None:
                return hit

        # The cache answers only if it passed its own strict gate. A compound
        # message goes to the LLM regardless: the cache returns one intent by
        # construction and structurally cannot see a second ask.
        cached: Classification | None = None
        if self._embedding is not None:
            cached = await _safe(self._embedding, text, language)
            if cached is not None and not (multi and self._llm_on_multi):
                return cached

        if self._llm is not None:
            verdict = await _safe(self._llm, text, language)
            if verdict is not None:
                return self._reconcile(cached, verdict)

        # LLM unavailable. A cache hit is better than nothing, but it is now the
        # fallback rather than the default.
        return cached

    @staticmethod
    def _reconcile(
        cached: Classification | None, verdict: Classification
    ) -> Classification:
        """The LLM is the authority. The cache can only corroborate it.

        Note what is deliberately absent: the old "a shrug never overrides a
        real classification" rule, which discarded every `unknown` in favour of
        a nearest neighbour and made rejection unreachable. An `unknown` from
        the authority now stands.
        """
        if cached is None:
            return verdict

        # Independent agreement is stronger evidence than either self-report,
        # and a cache hit already cleared a 0.95-similarity gate.
        if cached.intent == verdict.intent:
            return verdict.model_copy(
                update={"confidence": max(verdict.confidence, cached.confidence, 0.9)}
            )

        # Disagreement: the authority wins. The cache is retrieval, and
        # retrieval losing to comprehension is the whole point of the inversion.
        return verdict


async def _safe(classifier, text: str, language: str) -> Classification | None:
    """Run a tier; a broken tier must not take the router down with it."""
    try:
        return await classifier.classify(text, language)
    except Exception as exc:  # noqa: BLE001 — deliberately broad, see docstring
        log.warning("router tier '%s' failed: %s", classifier.name, exc)
        return None


def _elapsed(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


_default: IntentRouter | None = None


def get_router() -> IntentRouter:
    """Process-wide router. Reused so the embedding index is built once."""
    global _default
    if _default is None:
        _default = IntentRouter()
    return _default


async def route(message: str) -> RoutingDecision:
    """Convenience entry point for callers that don't manage a router."""
    return await get_router().route(message)
