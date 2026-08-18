"""Loads and validates `routing.json`.

Validation runs at load, not at request time. A typo'd intent name or a model
that isn't in `models` should break startup loudly — the alternative is a
silent fallback that quietly sends traffic to the wrong model for weeks.

`ROUTER_CONFIG_PATH` overrides the file, so an environment can ship its own
routing table without a rebuild.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from app.router.schemas import ModelName
from app.router.taxonomy import Complexity, Intent

DEFAULT_PATH = Path(__file__).with_name("routing.json")


class ConfigError(RuntimeError):
    """Raised at load time. Never raised while serving a request."""


MAX_CAPABILITY = "max_capability"


@dataclass(frozen=True)
class Thresholds:
    high: float
    low: float
    mid_band_capability_steps: int
    # A model name, or MAX_CAPABILITY meaning "the strongest model available".
    below_low: str


@dataclass(frozen=True)
class MultiIntentPolicy:
    extra_intent_weight: float
    constraint_weight: float
    escalate_at: float
    max_escalation_steps: int


@dataclass(frozen=True)
class RouterConfig:
    version: int
    models: dict[str, dict[str, Any]]
    tiers: dict[Complexity, ModelName]
    intent_routing: dict[Intent, ModelName]
    thresholds: Thresholds
    multi_intent: MultiIntentPolicy
    language_capability: dict[str, frozenset[str]]
    classifier: dict[str, Any]
    # Per-intent overrides — e.g. intents that must always use the LLM
    # regardless of cache confidence, because a wrong answer is transactional.
    intent_policy: dict[str, Any]
    # A model name, or MAX_CAPABILITY. Resolve with `resolve_floor()`.
    on_classifier_failure: str
    failure_confidence: float

    def model_for_intent(self, intent: Intent) -> ModelName:
        """Which model normally serves this intent. A tier decision."""
        return self.intent_routing[intent]

    # ---- the capability ladder -------------------------------------------
    #
    # Everything below concerns *capability only*. It never consults `tiers`,
    # which is what keeps "escalate" meaning "use a stronger model" no matter
    # how tiers happen to be assigned.

    def capability_of(self, model: ModelName) -> int:
        return int(self.models[model]["capability_rank"])

    def _ladder(self) -> list[tuple[str, dict[str, Any]]]:
        return sorted(self.models.items(), key=lambda kv: kv[1]["capability_rank"])

    def model_at_capability(self, rank: int) -> ModelName:
        ladder = self._ladder()
        clamped = max(0, min(rank, len(ladder) - 1))
        return cast(ModelName, ladder[clamped][0])

    def escalate(self, model: ModelName, steps: int = 1) -> ModelName:
        """`steps` rungs up the capability ladder, clamped at the strongest."""
        return self.model_at_capability(self.capability_of(model) + steps)

    def strongest_model(self) -> ModelName:
        return cast(ModelName, self._ladder()[-1][0])

    def resolve_floor(self, value: str) -> ModelName:
        """A configured model name, or MAX_CAPABILITY -> the strongest model."""
        if value == MAX_CAPABILITY:
            return self.strongest_model()
        return cast(ModelName, value)

    def deployment_for(self, model: ModelName) -> str:
        return str(self.models[model]["deployment"])

    def uses_max_completion_tokens(self, model: ModelName) -> bool:
        """Does this deployment reject `max_tokens`?

        The gpt-5 family does, and answers with HTTP 400. The classifier already
        knew this for its own call; the Dispatcher did not, so nano — the
        complex tier — could not answer at all and, being top of the capability
        ladder, had no rung to fall back to. Recording it per model means the
        next deployment with the same quirk is a config line, not a bug report.
        """
        return bool(self.models[model].get("uses_max_completion_tokens", False))

    def supports_temperature(self, model: ModelName) -> bool:
        return bool(self.models[model].get("supports_temperature", True))

    def llm_required(self) -> frozenset[str]:
        """Intents that must never be served from the embedding cache."""
        return frozenset(self.intent_policy.get("llm_required", []))


def _check_floor(value: str, check_model) -> str:
    if value != MAX_CAPABILITY:
        check_model(value, "failure.on_classifier_failure")
    return value


def _strip_comments(node: Any) -> Any:
    """Drop `_comment` keys so the file can document itself."""
    if isinstance(node, dict):
        return {k: _strip_comments(v) for k, v in node.items() if k != "_comment"}
    if isinstance(node, list):
        return [_strip_comments(v) for v in node]
    return node


def load_config(path: Path | None = None) -> RouterConfig:
    target = path or Path(os.environ.get("ROUTER_CONFIG_PATH", DEFAULT_PATH))

    try:
        raw = _strip_comments(json.loads(target.read_text()))
    except FileNotFoundError as exc:
        raise ConfigError(f"routing config not found: {target}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"routing config is not valid JSON: {exc}") from exc

    models = raw.get("models") or {}
    if not models:
        raise ConfigError("`models` must not be empty")

    known_models = set(models)

    missing_rank = [m for m, spec in models.items() if "capability_rank" not in spec]
    if missing_rank:
        raise ConfigError(
            f"models missing capability_rank: {sorted(missing_rank)}. It defines "
            "the escalation ladder and has no safe default."
        )

    ranks = [int(spec["capability_rank"]) for spec in models.values()]
    if len(set(ranks)) != len(ranks):
        raise ConfigError(
            f"capability_rank values must be distinct, got {sorted(ranks)}. "
            "Ties make the escalation ladder ambiguous."
        )

    def check_model(value: str, where: str) -> ModelName:
        if value not in known_models:
            raise ConfigError(
                f"{where}: '{value}' is not in `models` ({sorted(known_models)})"
            )
        return cast(ModelName, value)

    # ---- intent_routing must cover the taxonomy exactly ----------------
    routing_raw: dict[str, str] = raw.get("intent_routing") or {}
    known_intents = {i.value for i in Intent}

    unknown = sorted(set(routing_raw) - known_intents)
    if unknown:
        raise ConfigError(f"intent_routing has unknown intents: {unknown}")

    missing = sorted(known_intents - set(routing_raw))
    if missing:
        raise ConfigError(
            f"intent_routing is missing intents: {missing}. Every intent must map "
            "to a model — an unmapped intent would route by accident."
        )

    intent_routing = {
        Intent(name): check_model(model, f"intent_routing.{name}")
        for name, model in routing_raw.items()
    }

    # ---- tier assignment ------------------------------------------------
    tiers_raw: dict[str, str] = raw.get("tiers") or {}
    missing_tiers = {c.value for c in Complexity} - set(tiers_raw)
    if missing_tiers:
        raise ConfigError(f"tiers is missing: {sorted(missing_tiers)}")
    tiers = {
        Complexity(name): check_model(model, f"tiers.{name}")
        for name, model in tiers_raw.items()
    }

    # ---- thresholds -----------------------------------------------------
    th = raw.get("thresholds") or {}
    high, low = float(th.get("high", 0.85)), float(th.get("low", 0.60))
    if not 0.0 <= low <= high <= 1.0:
        raise ConfigError(
            f"thresholds must satisfy 0 <= low <= high <= 1 (got low={low}, high={high})"
        )
    below_low = str(th.get("below_low", MAX_CAPABILITY))
    if below_low != MAX_CAPABILITY:
        check_model(below_low, "thresholds.below_low")

    thresholds = Thresholds(
        high=high,
        low=low,
        mid_band_capability_steps=int(th.get("mid_band_capability_steps", 1)),
        below_low=below_low,
    )

    mi = raw.get("multi_intent") or {}
    multi_intent = MultiIntentPolicy(
        extra_intent_weight=float(mi.get("extra_intent_weight", 0.34)),
        constraint_weight=float(mi.get("constraint_weight", 0.17)),
        escalate_at=float(mi.get("escalate_at", 1.0)),
        max_escalation_steps=int(mi.get("max_escalation_steps", 1)),
    )

    lang_raw: dict[str, list[str]] = raw.get("language_capability") or {}
    for name in lang_raw:
        check_model(name, "language_capability")
    language_capability = {
        name: frozenset(langs) for name, langs in lang_raw.items()
    }

    failure = raw.get("failure") or {}

    return RouterConfig(
        version=int(raw.get("version", 1)),
        models=models,
        tiers=tiers,
        intent_routing=intent_routing,
        thresholds=thresholds,
        multi_intent=multi_intent,
        language_capability=language_capability,
        classifier=raw.get("classifier") or {},
        intent_policy=raw.get("intent_policy") or {},
        on_classifier_failure=_check_floor(
            str(failure.get("on_classifier_failure", MAX_CAPABILITY)),
            check_model,
        ),
        failure_confidence=float(failure.get("confidence", 0.0)),
    )


_lock = threading.Lock()


@lru_cache(maxsize=1)
def get_config() -> RouterConfig:
    return load_config()


def reload_config() -> RouterConfig:
    """Re-read from disk. For tests and for a future SIGHUP-style reload."""
    with _lock:
        get_config.cache_clear()
        return get_config()
