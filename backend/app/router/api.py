"""Optional HTTP surface for the router.

The router is primarily a library — import `route()` and call it in-process.
This exists so non-Python callers (and the stdlib WhatsApp agent, which has no
access to this venv) can reach it over HTTP without the router becoming a
separate deployable.

`/route` returns the full decision including diagnostics. `/route/contract`
returns exactly the four fields the spec mandates.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.auth import CurrentUser
from app.router.config import get_config, reload_config
from app.router.schemas import RoutingDecision
from app.router.service import IntentRouter, get_router

router = APIRouter(prefix="/api/router", tags=["router"])

RouterDep = Annotated[IntentRouter, Depends(get_router)]


class RouteRequest(BaseModel):
    message: str = Field(min_length=0, max_length=4000)


@router.post("/route", response_model=RoutingDecision)
async def route_message(
    body: RouteRequest, engine: RouterDep, user: CurrentUser
) -> RoutingDecision:
    return await engine.route(body.message)


@router.post("/route/contract")
async def route_message_contract(
    body: RouteRequest, engine: RouterDep, user: CurrentUser
) -> dict[str, object]:
    decision = await engine.route(body.message)
    return decision.as_contract()


@router.get("/config")
async def show_config(user: CurrentUser) -> dict[str, object]:
    """The live routing table, for confirming what a deploy is actually using."""
    cfg = get_config()
    return {
        "version": cfg.version,
        "models": {name: cfg.deployment_for(name) for name in cfg.models},  # type: ignore[arg-type]
        "capability_ladder": [
            cfg.model_at_capability(i) for i in range(len(cfg.models))
        ],
        "tiers": {t.value: m for t, m in cfg.tiers.items()},
        "thresholds": {
            "high": cfg.thresholds.high,
            "low": cfg.thresholds.low,
            "mid_band_capability_steps": cfg.thresholds.mid_band_capability_steps,
            "below_low": cfg.thresholds.below_low,
            "below_low_resolves_to": cfg.resolve_floor(cfg.thresholds.below_low),
        },
        "intent_routing": {i.value: m for i, m in cfg.intent_routing.items()},
    }


@router.post("/config/reload")
async def reload(
    user: CurrentUser, confirm: Annotated[bool, Query()] = False
) -> dict[str, object]:
    """Re-read routing.json without a restart.

    Requires `?confirm=true` so a stray POST can't swap the routing table of a
    live service by accident.
    """
    if not confirm:
        return {"reloaded": False, "hint": "pass ?confirm=true"}
    cfg = reload_config()
    return {"reloaded": True, "version": cfg.version}
