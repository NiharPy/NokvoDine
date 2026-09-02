"""Calls the answering model.

This is the other half of the routing boundary. `app.router` decides *which*
model; this module is the only thing that talks to it. The dependency runs one
way — chat imports router, never the reverse — which is what keeps "the router
must not call the answering model" true structurally rather than by convention.

Money still never reaches a model. The dispatcher may let a model *talk* about
prices, but every number it is given was computed in Python (README §5).
"""

from __future__ import annotations

import json
import time
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from app.router.config import RouterConfig, get_config
from app.router.schemas import ModelName, RoutingDecision

log = logging.getLogger("nokvo.chat")

CHAT_API_VERSION = "2024-05-01-preview"
# Generous overall, because a long answer legitimately streams for a while.
REQUEST_TIMEOUT = 60.0
# Strict on the handshake, because *reaching* Azure either works in a moment or
# is not going to. Without this, an unreachable endpoint — DNS down, wrong
# host, network gone — consumed the whole 60s before raising, and the diner sat
# in front of a silent stream for a minute to be told it was unavailable.
CONNECT_TIMEOUT = 5.0


class DispatchError(RuntimeError):
    pass


@dataclass(frozen=True)
class Attempt:
    """One try at answering, recorded so the caller can see fallbacks."""

    model: ModelName
    deployment: str
    status: int | None
    error: str | None = None

    # ⚠️ USAGE IS ONLY EVER PRESENT BECAUSE `stream_options` ASKS FOR IT.
    # A streaming completion returns no usage block by default — see
    # `_STREAM_OPTIONS` below — so before that was sent these were always None
    # and any accounting built on them would have silently recorded nothing
    # while looking like it worked.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    #: Wall time from request to the stream closing, in milliseconds.
    latency_ms: float | None = None


class Dispatcher:
    """Streams a completion from whichever model the router chose.

    On 429 it retries one tier **up**, not down: each model family has its own
    separate quota, so the tier above is the one with headroom. Retrying the
    same deployment would just hit the same exhausted bucket, and dropping a
    tier would land on a weaker model for a message already judged harder.
    """

    def __init__(self, config: RouterConfig | None = None) -> None:
        self._config = config or get_config()

    def _url(self, endpoint: str, deployment: str) -> str:
        return (
            f"{endpoint.rstrip('/')}/openai/deployments/{deployment}"
            f"/chat/completions?api-version={CHAT_API_VERSION}"
        )

    def _credentials(self) -> tuple[str, str]:
        endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
        api_key = os.environ.get("AZURE_AI_API_KEY", "")
        if not endpoint or not api_key:
            raise DispatchError("AZURE_AI_ENDPOINT / AZURE_AI_API_KEY are unset")
        return endpoint, api_key

    async def stream(
        self,
        decision: RoutingDecision,
        messages: list[dict[str, str]],
        max_tokens: int = 800,
        temperature: float = 0.4,
    ) -> AsyncIterator[tuple[str, object]]:
        """Yield ('delta', text) chunks, then ('done', [Attempt, ...]).

        Fallback is bounded to one step. Walking the whole ladder on repeated
        429s would turn a quota problem into a bill problem.
        """
        endpoint, api_key = self._credentials()
        attempts: list[Attempt] = []

        # One rung up the CAPABILITY ladder — a stronger model with its own
        # quota pool. Never the tier ordering, which may not be capability order.
        candidates: list[ModelName] = [decision.model]
        higher = self._config.escalate(decision.model, 1)
        if higher != decision.model:
            candidates.append(higher)

        for model in candidates:
            deployment = self._config.deployment_for(model)
            # Per-model, from config. Sending `max_tokens` or `temperature` to
            # a gpt-5 deployment is a hard 400, not a warning.
            body: dict = {
                "messages": messages,
                "stream": True,
                # ⚠️ WITHOUT THIS THERE IS NO TOKEN COUNT, AT ALL. A streaming
                # completion sends deltas and then stops; the usage block is
                # opt-in, and asking for it adds one final chunk whose
                # `choices` is empty and whose `usage` is the whole call's.
                # `_sse_deltas` is what picks it out.
                "stream_options": _STREAM_OPTIONS,
            }
            if self._config.uses_max_completion_tokens(model):
                body["max_completion_tokens"] = max_tokens
            else:
                body["max_tokens"] = max_tokens
            if self._config.supports_temperature(model):
                body["temperature"] = temperature

            started = time.perf_counter()
            try:
                timeout = httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream(
                        "POST",
                        self._url(endpoint, deployment),
                        headers={"api-key": api_key, "Content-Type": "application/json"},
                        json=body,
                    ) as response:
                        if response.status_code == 429:
                            await response.aread()
                            attempts.append(
                                Attempt(model, deployment, 429, "rate limited")
                            )
                            log.warning(
                                "429 on %s (%s) — falling back one tier up",
                                model,
                                deployment,
                            )
                            continue

                        if response.status_code != 200:
                            detail = (await response.aread()).decode()[:200]
                            attempts.append(
                                Attempt(model, deployment, response.status_code, detail)
                            )
                            raise DispatchError(
                                f"{model} HTTP {response.status_code}: {detail}"
                            )

                        usage: dict = {}
                        async for delta in _sse_deltas(response, usage):
                            yield "delta", delta

                        attempts.append(
                            Attempt(
                                model,
                                deployment,
                                200,
                                prompt_tokens=usage.get("prompt_tokens"),
                                completion_tokens=usage.get("completion_tokens"),
                                latency_ms=(time.perf_counter() - started) * 1000,
                            )
                        )
                        yield "done", attempts
                        return

            except httpx.HTTPError as exc:
                attempts.append(Attempt(model, deployment, None, str(exc)))
                log.warning("transport error on %s: %s", model, exc)
                continue

        raise DispatchError(
            "every candidate model failed: "
            + "; ".join(f"{a.model}={a.status or a.error}" for a in attempts)
        )


    async def complete(
        self,
        decision: RoutingDecision,
        messages: list[dict[str, str]],
        max_tokens: int = 400,
        temperature: float = 0.3,
    ) -> tuple[str, list[Attempt]]:
        """Collect a whole answer instead of streaming it.

        WhatsApp has no notion of a partial message — you send one text or you
        send nothing — so the streaming interface that suits the console is the
        wrong shape here. This reuses `stream()` rather than duplicating the
        model selection, capability fallback and quota handling, which are the
        parts that took measurement to get right.
        """
        chunks: list[str] = []
        attempts: list[Attempt] = []
        async for kind, payload in self.stream(
            decision, messages, max_tokens=max_tokens, temperature=temperature
        ):
            if kind == "delta":
                chunks.append(str(payload))
            elif kind == "done":
                attempts = payload  # type: ignore[assignment]
        return "".join(chunks).strip(), attempts


#: What `stream_options` asks for. Named so the one place that turns token
#: accounting on is greppable, and so the reason lives beside the value.
_STREAM_OPTIONS = {"include_usage": True}


async def _sse_deltas(
    response: httpx.Response, usage: dict | None = None
) -> AsyncIterator[str]:
    """Pull text deltas out of an Azure/OpenAI SSE stream.

    ⚠️ THE USAGE CHUNK HAS NO `choices` AND IS EASY TO DROP. With
    `stream_options.include_usage`, the provider sends one final chunk whose
    `choices` is an empty list and whose `usage` carries the whole call's token
    counts. Code that only looks inside `choices` — which is what this did —
    walks straight past it. `usage` is filled in place rather than yielded so
    the delta stream keeps its single type.
    """
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue

        # The final chunk. Present only because `stream_options` asked.
        if usage is not None and chunk.get("usage"):
            usage.update(chunk["usage"])

        for choice in chunk.get("choices") or []:
            # Azure emits an empty first chunk carrying only a role; skip it.
            piece = (choice.get("delta") or {}).get("content")
            if piece:
                yield piece
