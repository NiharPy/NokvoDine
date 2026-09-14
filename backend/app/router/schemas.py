"""The router's public contract.

`RoutingDecision` is what callers get. Its first four fields are exactly the
JSON shape the spec requires; everything after is diagnostic and can be dropped
with `decision.as_contract()` when a caller wants only the contract.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.router.taxonomy import Complexity, Intent

ModelName = Literal["mistral-small", "deepseek-flash", "nano"]

# Which tier produced the classification. Useful in logs for spotting the LLM
# tier firing more than expected, which is the main cost regression to watch.
Source = Literal["fastpath", "embedding", "llm", "failure"]


class IntentSignal(BaseModel):
    """One candidate intent from a classifier."""

    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)


class Classification(BaseModel):
    """A classifier's full opinion, before any routing policy is applied."""

    model_config = ConfigDict(frozen=True)

    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    source: Source
    # Every intent detected, primary first. Length > 1 drives multi-intent scoring.
    intents: list[Intent] = Field(default_factory=list)
    # Distinct constraints spotted (budget, party size, dietary, spice…).
    # Count only — the router does not extract or resolve them.
    constraint_count: int = 0
    # BCP-47-ish tag, or a code-switch marker like "hi-en". Recorded, and
    # deliberately not used to pick a model unless language_capability says so.
    language: str = "und"
    runner_up: IntentSignal | None = None


class RoutingDecision(BaseModel):
    """What the router returns. The caller then invokes `model` itself."""

    model_config = ConfigDict(frozen=True)

    intent: Intent
    model: ModelName
    confidence: float = Field(ge=0.0, le=1.0)
    complexity: Complexity

    # ---- diagnostics, outside the required contract -----------------
    source: Source = "embedding"
    language: str = "und"
    #: ⚠️ **NO LONGER DIAGNOSTIC-ONLY.** Every intent found in the message, the
    #: primary included. `CartPipeline.handle` reads this to notice a
    #: confirmation riding along with an order — but ONLY for a transcribed
    #: voice note, because speech is what puts two intents in one utterance.
    #: A typed message still applies exactly one operation.
    intents: list[Intent] = Field(default_factory=list)
    constraint_count: int = 0
    # Why the final model differs from the intent's mapped model, if it does.
    # e.g. "confidence 0.71 in [0.60, 0.85] → escalated one tier"
    escalation_reason: str | None = None
    latency_ms: float | None = None

    def as_contract(self) -> dict[str, object]:
        """Exactly the four fields the spec mandates, nothing else."""
        return {
            "intent": self.intent.value,
            "model": self.model,
            "confidence": round(self.confidence, 4),
            "complexity": self.complexity.value,
        }
