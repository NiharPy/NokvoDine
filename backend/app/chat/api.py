"""POST /api/chat — route, then answer.

Emits the Vercel AI SDK **UI message stream** protocol so the Next.js frontend
(README §3) can consume it with `useChat` and render tool results as components
later, rather than needing a second backend.

⚠️ The wire format below targets AI SDK v5's data-stream protocol. It has been
verified server-side (well-formed SSE, correct ordering) but **not yet against a
live `useChat` client** — no frontend consumes it as of 2026-08-17. Check the
event names against the installed `ai` package version when wiring the UI.

The routing decision is emitted as the first data event, before any token, so
the client can show which model is answering while it streams.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.chat import language
from app.chat.dispatcher import Attempt, DispatchError, Dispatcher
from app.core.config import settings
from app.core.ratelimit import Ceiling, SlidingWindow, limiter
from app.router.service import IntentRouter, get_router

log = logging.getLogger("nokvo.chat.api")

# PUBLIC, deliberately: `/dine` is the central discovery surface and a diner
# arriving there has not signed in. Requiring a console session made a
# stranger's very first message fail — on the one surface built for strangers.
#
# The session dependency was the only thing this endpoint used auth for; the
# handler never read the user. Nothing else calls it.
#
# TWO limits, because they fail differently. The per-client one assumes an
# abuser has one address; the global one assumes nothing and is what actually
# bounds the bill. See app/core/ratelimit.py.
_LIMIT = SlidingWindow(limit=settings.chat_rate_per_minute, window=60.0)
_CEILING = Ceiling(limit=settings.chat_ceiling_per_hour, window=3600.0)

router = APIRouter(prefix="/api/chat", tags=["chat"])

RouterDep = Annotated[IntentRouter, Depends(get_router)]

SYSTEM_PROMPT = """You are the NOKVO Dine assistant for a restaurant on WhatsApp.

Answer in the same language and script the diner used. If they wrote in Telugu
script, answer in Telugu script; if they wrote romanised Hinglish, answer the
same way.

Never invent prices, totals, taxes or delivery fees. If you do not have a
number, say so and offer to check — do not estimate."""


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=0, max_length=4000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)

    # 40 messages of 4,000 characters is 160,000 characters — roughly 40k
    # tokens billed per request, which was survivable while a login stood in
    # front of this and is not now. No real conversation with a diner comes
    # close to 20,000; a pasted novel does.
    @field_validator("messages")
    @classmethod
    def _total_length(cls, messages: list[ChatMessage]) -> list[ChatMessage]:
        total = sum(len(m.content) for m in messages)
        if total > 20_000:
            raise ValueError("conversation is too long")
        return messages


def _sse(event: dict[str, object]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _stream(
    body: ChatRequest, engine: IntentRouter
) -> AsyncIterator[str]:
    latest = next(
        (m.content for m in reversed(body.messages) if m.role == "user"), ""
    )

    decision = await engine.route(latest)
    text_id = uuid.uuid4().hex[:12]

    yield _sse({"type": "start"})
    # Routing metadata first, so the UI can label the answer before it arrives.
    yield _sse(
        {
            "type": "data-routing",
            "id": text_id,
            "data": {
                **decision.as_contract(),
                "source": decision.source,
                "language": decision.language,
                "latency_ms": decision.latency_ms,
            },
        }
    )
    yield _sse({"type": "text-start", "id": text_id})

    # The router has ALREADY detected the language — it is emitted in the
    # `data-routing` event above — so pin it explicitly rather than leaving the
    # model to re-derive it from the text. Left to infer, it drifts: asked
    # "Best biryani near me" in English, this endpoint answered in Telugu
    # script. `app/chat/composer.py` has passed this instruction since it was
    # written; this endpoint simply never did.
    #
    # Placed immediately before the latest turn, matching the composer, so the
    # instruction is the last thing read before the answer is written.
    turns = [{"role": m.role, "content": m.content} for m in body.messages]
    hint = {"role": "system", "content": language.instruction(decision.language)}
    conversation = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + turns[:-1]
        + [hint]
        + turns[-1:]
    )

    dispatcher = Dispatcher()
    attempts: list[Attempt] = []

    try:
        async for kind, payload in dispatcher.stream(decision, conversation):
            if kind == "delta":
                yield _sse({"type": "text-delta", "id": text_id, "delta": payload})
            elif kind == "done":
                attempts = payload  # type: ignore[assignment]
    except DispatchError as exc:
        log.error("dispatch failed: %s", exc)
        yield _sse({"type": "error", "errorText": "The assistant is unavailable."})
        yield _sse({"type": "text-end", "id": text_id})
        yield _sse({"type": "finish"})
        yield "data: [DONE]\n\n"
        return

    yield _sse({"type": "text-end", "id": text_id})

    # Which deployment actually answered — differs from the decision whenever a
    # 429 forced a fallback, and that divergence is the thing worth alerting on.
    if attempts:
        yield _sse(
            {
                "type": "data-served",
                "id": text_id,
                "data": {
                    "served_by": attempts[-1].model,
                    "deployment": attempts[-1].deployment,
                    "fell_back": len(attempts) > 1,
                },
            }
        )

    yield _sse({"type": "finish"})
    yield "data: [DONE]\n\n"


@router.post(
    "", dependencies=[Depends(limiter(_LIMIT, "messages", _CEILING))]
)
async def chat(body: ChatRequest, engine: RouterDep):
    return StreamingResponse(
        _stream(body, engine),
        media_type="text/event-stream",
        headers={
            "x-vercel-ai-ui-message-stream": "v1",
            "Cache-Control": "no-cache",
            # Proxies that buffer will destroy streaming; Container Apps' does not,
            # but nginx in front of it would.
            "X-Accel-Buffering": "no",
        },
    )
