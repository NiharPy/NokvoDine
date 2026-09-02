"""Recording what a model call cost, without recording what it said.

⚠️ NEVER ON THE CRITICAL PATH. A diner has already received their answer by the
time this runs; a failure to write the row must not turn a successful reply into
an error. Same rule as `OrderService._issue_invoice` in §65 — the thing that
happened in the world is more important than the record of it, and the record
can be reconstructed from logs if it comes to that.

⚠️ AND NEVER THE MESSAGES. See `app/models/llm_call.py`. This module is handed
`Attempt` objects and a `RoutingDecision`; it is never handed the conversation,
which is the cheapest possible way to guarantee it cannot store one.
"""

from __future__ import annotations

import logging

from app.core.db import SessionLocal
from app.core.observability import (
    LLM_CALLS,
    LLM_FALLBACKS,
    LLM_SECONDS,
    LLM_TOKENS,
)
from app.models import LLMCall

log = logging.getLogger("nokvo.chat.accounting")


async def record(
    attempts: list,
    decision,
    *,
    restaurant_id: int | None = None,
) -> None:
    """Write one row and update the metrics for a finished turn.

    Takes the whole attempt list rather than the last one, because the FALLBACK
    is the interesting event: `len(attempts) > 1` means a 429 pushed this turn
    onto a costlier model, and that is a quota problem turning into a bill
    problem — which is exactly what nobody notices until the invoice.
    """
    if not attempts:
        return

    served = attempts[-1]
    fell_back = len(attempts) > 1

    # Metrics first: they are in-process and cannot fail, so a database problem
    # never costs the dashboard as well.
    try:
        LLM_CALLS.labels(
            model=str(served.model),
            status="ok" if served.status == 200 else "error",
        ).inc()
        if served.latency_ms is not None:
            LLM_SECONDS.labels(model=str(served.model)).observe(
                served.latency_ms / 1000
            )
        if served.prompt_tokens:
            LLM_TOKENS.labels(model=str(served.model), kind="prompt").inc(
                served.prompt_tokens
            )
        if served.completion_tokens:
            LLM_TOKENS.labels(model=str(served.model), kind="completion").inc(
                served.completion_tokens
            )
        if fell_back:
            LLM_FALLBACKS.labels(
                from_model=str(attempts[0].model), to_model=str(served.model)
            ).inc()
    except Exception:  # noqa: BLE001 - never fail a reply for a counter
        log.exception("could not update llm metrics")

    # ⚠️ ITS OWN SESSION. The request's session may already be closed by the
    # time a streaming response finishes — FastAPI finalises `yield`
    # dependencies when the handler returns, and this runs as the stream
    # drains. Reusing it would be a use-after-close, which is the same trap
    # `app/api/webhooks.py` documents for its background task.
    try:
        async with SessionLocal() as db:
            db.add(
                LLMCall(
                    model=str(served.model),
                    deployment=served.deployment,
                    intent=getattr(decision, "intent", None)
                    and str(decision.intent),
                    source=getattr(decision, "source", None)
                    and str(decision.source),
                    router_latency_ms=getattr(decision, "latency_ms", None),
                    completion_latency_ms=served.latency_ms,
                    prompt_tokens=served.prompt_tokens,
                    completion_tokens=served.completion_tokens,
                    status="ok" if served.status == 200 else "error",
                    fell_back=fell_back,
                    restaurant_id=restaurant_id,
                )
            )
            await db.commit()
    except Exception:  # noqa: BLE001 - the diner already has their answer
        log.exception("could not record an llm call")
