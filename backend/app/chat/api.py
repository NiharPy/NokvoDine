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

THE ANSWER IS GROUNDED, as of the discovery-cards work. This endpoint used to
have no database access at all, so it wrote prose about kitchens it could not
see — and did invent one (README §33). It now runs a real discovery search on
the diner's message BEFORE the model writes, hands the model the rows it found,
and streams those same rows to the client as `data-places` for the cards. The
model phrases; the database decides which kitchens exist (README §26).

Retrieval is mechanical — `app/discovery/query.parse` — not a second model
call. README §2's third trap records the classifier prompt as most of the bill,
and §32 rejected a second extraction call for exactly this reason. It also runs
CONCURRENTLY with routing, which already costs ~2.5-3.5s, so it is free in
wall-clock terms.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.discovery import Place, find_places
from app.chat import language
from app.chat import accounting
from app.core import limits
from app.chat.dispatcher import Attempt, DispatchError, Dispatcher
from app.chat.options import OptionsFilter
from app.chat.options import payload as options_payload
from app.core.config import settings
from app.core.db import get_session
from app.core.money import rupees
from app.core.ratelimit import Ceiling, SlidingWindow, limiter
from app.discovery.query import Craving, parse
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
SessionDep = Annotated[AsyncSession, Depends(get_session)]

SYSTEM_PROMPT = """You are NOKVO Dine, a food concierge for Hyderabad. A diner
tells you what they feel like eating and you help them decide WHERE to eat.

YOU DO NOT TAKE ORDERS. No carts, no totals, no payment, no delivery address,
no phone number — ever, even if the diner offers one. When they have chosen,
they message that restaurant on WhatsApp themselves, and the button to do it is
already on their screen under each restaurant. If they ask you to place an
order, tell them to tap that button.

KITCHENS FOUND is a live search of the restaurants on this platform, run on
their message before you were asked. It is the ONLY thing you know about what
exists.

- Name ONLY restaurants and dishes that appear in KITCHENS FOUND.
- Never invent a restaurant, a dish, a price, a distance or an opening time.
- If it is empty, or nothing in it suits, say you could not find that here and
  ask ONE question that would let you search again. Do not suggest a restaurant
  from your own knowledge — it is not on this platform and the diner cannot
  reach it from here.

The diner is ALREADY LOOKING at those restaurants and their dishes, as cards,
with prices, next to your reply. So:

- Do not list the dishes back to them, and do not repeat prices.
- Two or three sentences. Say what these kitchens are good at, and which one
  you would pick and why. Then stop.
- Never write "here are the results", "see below", or "as shown above".

Answer in the same language and script the diner used. If they wrote in Telugu
script, answer in Telugu script; if they wrote romanised Hinglish, answer the
same way.

When your reply ENDS BY ASKING the diner something — a question, or a request
to confirm — add one final line, exactly in this form:

[[OPTIONS]] First answer | Second answer | Third answer

Rules for that line:
- Only when you are actually asking. A reply that just states something, or
  ends with a suggestion rather than a question, gets no line at all.
- Two or three options normally, and never more than ten.
- Each option is what the DINER would say back to you, not what you would say.
- Write them in the same language and script as the rest of your reply.
- Keep each one under 20 characters, and make them mutually exclusive.
- Never mention this line, never explain it, and never put it anywhere except
  the very end of your reply."""

# WHAT WAS REMOVED FROM THE PROMPT ABOVE, and why it is recorded rather than
# just deleted: the `[[ADDRESS]]` instruction.
#
# README §33 built a delivery-address form for this surface after the floor
# model asked a diner for their address — and then stated the real fix: `/dine`
# is public discovery, takes no orders, and hands off to the restaurant's own
# WhatsApp, so the question should never have been asked. That fix is here. The
# sentinel machinery in `app/chat/options.py` and `AddressForm.tsx` are left
# exactly as they are, tests and all: they are correct, and WhatsApp Flows is
# where an address belongs. This surface simply stops asking for one.


def _kitchens_block(places: list[Place]) -> str:
    """The retrieved rows, as the model is allowed to see them.

    Shaped on `ReplyComposer._facts` in app/chat/composer.py and carrying the
    same promise: everything in here came out of the database a moment ago, so
    a model that stays inside it cannot be wrong about what exists.

    Deliberately terse. This block is billed on every message it appears in,
    and the diner is looking at the cards — the model needs enough to have an
    opinion, not enough to recite the menu back.
    """
    lines: list[str] = []
    for place in places:
        where = " · ".join(
            filter(None, (place.cuisine, place.locality))
        )
        marks = []
        if place.distance_km is not None:
            marks.append(f"{place.distance_km} km away")
        if place.open_now is False:
            marks.append(f"CLOSED NOW, opens {place.opens_at}")
        if not place.accepts_orders:
            marks.append("not taking orders right now")
        head = f"{place.name} — {where}" if where else place.name
        lines.append(f"{head}{' (' + ', '.join(marks) + ')' if marks else ''}")

        for dish in place.dishes:
            tags = ", ".join(
                filter(
                    None,
                    (
                        "veg" if dish.veg else "non-veg",
                        f"spice: {dish.spice}" if dish.spice else None,
                        "popular" if dish.popular else None,
                    ),
                )
            )
            lines.append(f"    {dish.name} {rupees(dish.price_paise)} [{tags}]")
        hidden = place.dish_count - len(place.dishes)
        if hidden > 0:
            # "matched", not "on their menu": `dish_count` counts what matched
            # the craving, and a kitchen's menu is nearly always larger. The
            # model must not tell a diner the menu is four dishes long.
            lines.append(f"    (+{hidden} more matched, not listed)")

    return "KITCHENS FOUND\n" + "\n".join(lines)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=0, max_length=4000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)

    # The diner's coordinates, when they have granted them, so the kitchens on
    # the cards can say how far away they are. Same bounds as
    # `/api/discovery/search`.
    #
    # NOTHING IS STORED. This endpoint is stateless — the client sends the whole
    # conversation every turn and no row is written server-side — so a
    # coordinate travels with one request, is used to compute one distance, and
    # is gone. That is the same argument README §33 makes about the address
    # form, and it is worth stating here for the same reason: a field that
    # carries someone's location invites the assumption that something now
    # keeps it.
    #
    # Optional, and the surface must stay correct without it: distance is then
    # null, and a kitchen with unknown distance is never described as near.
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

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


async def _retrieve(
    db: AsyncSession, craving: Craving, lat: float | None, lng: float | None
) -> list[Place]:
    """Kitchens for this craving, or none — but never an exception.

    `find_places` already swallows a timeout and a `SQLAlchemyError`. This
    catches everything else on top of that, and the breadth is the point: the
    cards are an enhancement and the REPLY is the product. A discovery outage
    must cost the diner their cards, never their answer.
    """
    try:
        return await find_places(db, craving, lat, lng)
    except Exception:  # noqa: BLE001 — see the docstring
        log.exception("place retrieval failed; answering without cards")
        return []


async def _stream(
    body: ChatRequest, engine: IntentRouter, db: AsyncSession
) -> AsyncIterator[str]:
    latest = next(
        (m.content for m in reversed(body.messages) if m.role == "user"), ""
    )

    # `start` goes out BEFORE routing, and the ordering is load-bearing.
    #
    # `engine.route()` awaits the LLM classifier, which takes ~2.5-3.5s on a
    # good day and has been seen to hang far longer when Azure is slow. Emitted
    # after it, the client holds an open 200 response with zero bytes in it for
    # the whole wait — indistinguishable from a dead backend, and the UI sits
    # on "Thinking" with no way to tell the difference. One event up front says
    # the connection is alive before anything is known about the answer.
    yield _sse({"type": "start"})

    # CONCURRENT, and that is the whole reason retrieval is affordable here.
    # Routing awaits an LLM classifier at ~2.5-3.5s; the search is a couple of
    # indexed queries at tens of milliseconds. Run in sequence they add up; run
    # together the search costs nothing a diner can perceive.
    craving = parse(latest)
    decision, places = await asyncio.gather(
        engine.route(latest),
        _retrieve(db, craving, body.lat, body.lng),
    )
    text_id = uuid.uuid4().hex[:12]

    # Routing metadata next, so the UI can label the answer before it arrives.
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
    # The cards, BEFORE the first token. They are ready in a fraction of the
    # time the answer takes, and a diner who can already see four kitchens is
    # not waiting on a blank panel while the prose is written.
    #
    # Omitted ENTIRELY when nothing was found, exactly as `data-options` is
    # when the model asked nothing: an absent part means "nothing matched", and
    # an empty list would have the client render a "0 kitchens" header.
    if places:
        yield _sse(
            {
                "type": "data-places",
                "id": text_id,
                "data": {
                    "places": [place.model_dump() for place in places],
                    # The resolved query rides along so the client can re-run
                    # exactly this search with coordinates attached when the
                    # diner asks to see distances, and get the same kitchens
                    # back rather than a different set.
                    "query": " ".join(craving.terms),
                    "filters": {
                        "veg": craving.veg,
                        "max_price_paise": craving.max_price_paise,
                        "spice": craving.spice,
                    },
                    "located": body.lat is not None and body.lng is not None,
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
    # The retrieved rows go in immediately before the latest turn, next to the
    # language hint and for the same reason: they are the last thing read
    # before the answer is written. Absent when nothing was found, which the
    # prompt already covers — "if it is empty, say you could not find that
    # here" reads identically whether the block is empty or missing.
    grounding = (
        [{"role": "system", "content": _kitchens_block(places)}] if places else []
    )
    conversation = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + turns[:-1]
        + grounding
        + [hint]
        + turns[-1:]
    )

    # ⚠️ THE SPEND CAP, CHECKED BEFORE THE MODEL IS CALLED AND NOT BEFORE THE
    # SEARCH. The kitchens have already been found and streamed as cards by this
    # point, so a diner who arrives at the ceiling still gets somewhere to eat —
    # they lose the prose, not the product. Refusing at the top of the handler
    # would have turned a budget control into an outage. See `app/core/limits.py`.
    if not await limits.within_daily_budget(db):
        yield _sse(
            {
                "type": "text-delta",
                "id": text_id,
                "delta": (
                    "I'm at my limit for today, so I can't write a "
                    "recommendation — but the kitchens above are a real search "
                    "of what's near you. Tap one to order."
                ),
            }
        )
        yield _sse({"type": "text-end", "id": text_id})
        yield _sse({"type": "finish"})
        yield "data: [DONE]\n\n"
        return

    dispatcher = Dispatcher()
    attempts: list[Attempt] = []
    # Strips the model's `[[OPTIONS]]` trailer out of the stream before any of
    # it can be sent. See app/chat/options.py — the filter holds back the tail
    # of every delta so a sentinel split across chunks is never half-emitted.
    trailer = OptionsFilter()

    try:
        async for kind, payload in dispatcher.stream(decision, conversation):
            if kind == "delta":
                visible = trailer.feed(payload)
                if visible:
                    yield _sse(
                        {"type": "text-delta", "id": text_id, "delta": visible}
                    )
            elif kind == "done":
                attempts = payload  # type: ignore[assignment]
    except DispatchError as exc:
        log.error("dispatch failed: %s", exc)
        yield _sse({"type": "error", "errorText": "The assistant is unavailable."})
        yield _sse({"type": "text-end", "id": text_id})
        yield _sse({"type": "finish"})
        yield "data: [DONE]\n\n"
        return

    # Whatever the filter was holding back when the stream ended. Non-empty
    # only when no trailer arrived, which is the common case.
    tail, asked, choices = trailer.finish()
    if tail:
        yield _sse({"type": "text-delta", "id": text_id, "delta": tail})

    yield _sse({"type": "text-end", "id": text_id})

    # What it cost and how long it took. After the reply is complete and
    # deliberately never blocking it — `app/chat/accounting.py` argues why, and
    # why it is handed no message content.
    await accounting.record(attempts, decision)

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

    # The tappable answers, when the reply asked something. Omitted entirely
    # otherwise — a question mark is not required to produce buttons, but a
    # button is never produced without the model having asked for one.
    if asked == "address":
        # STRIPPED, AND NOT ACTED ON. The prompt above tells the model never to
        # ask for an address, so reaching here means it ignored the
        # instruction — and rendering a form that collects a home address and a
        # phone number, on a surface that takes no orders and can do nothing
        # with either, is precisely the harm README §33 identified.
        #
        # `OptionsFilter` has already removed the sentinel from the visible
        # text, so the diner sees a clean reply and no form. Logged because a
        # model drifting back into an ordering flow is worth knowing about; the
        # floor model does it when routing has failed.
        log.warning("model asked for an address on /dine; suppressed")
    else:
        offered = options_payload(choices)
        if offered:
            yield _sse({"type": "data-options", "id": text_id, "data": offered})

    yield _sse({"type": "finish"})
    yield "data: [DONE]\n\n"


@router.post(
    "", dependencies=[Depends(limiter(_LIMIT, "messages", _CEILING))]
)
async def chat(body: ChatRequest, engine: RouterDep, db: SessionDep):
    return StreamingResponse(
        _stream(body, engine, db),
        media_type="text/event-stream",
        headers={
            "x-vercel-ai-ui-message-stream": "v1",
            "Cache-Control": "no-cache",
            # Proxies that buffer will destroy streaming; Container Apps' does not,
            # but nginx in front of it would.
            "X-Accel-Buffering": "no",
        },
    )
