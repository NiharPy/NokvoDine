"""NOKVO Dine intent router.

Decides *which model* should answer a message. It never answers one, and it
never calls the answering model — callers take the decision and dispatch.

    from app.router import route

    decision = await route("rendu chicken biryani add cheyyi")
    decision.as_contract()
    # {"intent": "simple_cart_add", "model": "phi-4-mini",
    #  "confidence": 0.99, "complexity": "simple"}

Which model serves which intent is `routing.json`, not code.
"""

from app.router.config import RouterConfig, get_config, reload_config
from app.router.policy import complexity_score, decide
from app.router.schemas import Classification, RoutingDecision
from app.router.service import IntentRouter, get_router, route
from app.router.taxonomy import Complexity, Intent

__all__ = [
    "Classification",
    "Complexity",
    "Intent",
    "IntentRouter",
    "RouterConfig",
    "RoutingDecision",
    "complexity_score",
    "decide",
    "get_config",
    "get_router",
    "reload_config",
    "route",
]
