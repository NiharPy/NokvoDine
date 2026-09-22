"""Reading a sentence at the front door, and answering a question with one.

⚠️ THIS IS THE MODEL CALL `handler.py` SPENT ITS OPENING PARAGRAPH REFUSING,
and the refusal is worth restating before it is overturned, because most of it
was right:

    "`parse()` runs in microseconds, costs nothing, and is exhaustively
     testable. A sentence it cannot read comes back empty and the diner is
     asked what they want, which is what a model would have to do anyway when
     it guessed wrong — only silently, and for money."

WHAT THAT ARGUMENT DID NOT COVER. It assumed every message is an attempt to
name a dish, and that the only failure is failing to name one. Three kinds of
message break it, and together they are most of what a stranger actually sends
to a number that says "tell me what you're in the mood for":

  1. **Questions.** "What's good for a first date?" is not a dish name, and
     `parse()` does not come back empty on it — it returns the term `date` and
     searches menus for it. The old escape hatch ("comes back empty, so ask")
     never fires. The diner gets a confident, wrong, empty answer instead of a
     clarifying question, which is the one outcome the docstring argued could
     not happen.

  2. **Native script.** `fold()` preserves Telugu and Devanagari, so
     "నాకు కారంగా ఏదైనా కావాలి" survives folding intact and is handed to a LIKE
     query against Latin menu names. Zero rows, then "nothing within 5 km of
     you just yet" — a sentence that blames the market for a parser problem.
     `query.STOPWORDS` carries romanised Hindi and Telugu precisely because
     README §30 promises an answer in the diner's own script, and that promise
     was kept for the reply and broken for the retrieval.

  3. **Moods.** "Something light, nothing heavy, not too far" contains no noun
     a menu holds. `query.py` knew this — it is why the price, veg and spice
     filters exist — and a mood outside those three families still reads as
     empty.

WHAT IS KEPT. The parser still answers every message it is actually good at,
which is the common one: a tapped row, or a bare dish name. `needs_model` is
the gate, and it is deliberately biased towards the free path — a message that
looks like a dish name never reaches a model, so "biryani" costs what it always
cost.

⚠️ AND IT RUNS ON NANO, NOT ON THE SERVING TIERS. `routing.json` gives
`mistral-small` and `deepseek-flash` 20 units each — 20K TPM, which at a
composed prompt plus an 800-token reservation is roughly eight messages a
minute for the whole platform. This is the highest-volume unauthenticated
surface in the product and it must not compete with restaurant ordering for
that. `gpt-5-4-nano` holds 5000 units, so the front door is pointed at the
deployment with headroom and the cheap tiers are left to the kitchens.

⚠️ EVERY CALL FAILS OPEN TO THE PARSER. A model outage, a 429, a malformed
answer and a tripped spend cap all return None here, and `handler.py` falls
back to `query.parse` and the static copy — which is to say, to exactly the bot
that existed before this module. An intelligence upgrade that can take the
front door down with it is not an upgrade.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass

import httpx

from app.chat import language as lang
from app.core import limits
from app.core.config import settings
from app.core.similarity import fold
from app.discovery.query import MAX_TERMS, Craving

log = logging.getLogger("nokvo.platform_bot.understand")

#: The deployment and the reasons for it are in the module docstring. Read from
#: the router's config so the front door follows a deployment rename rather than
#: pinning a second copy of the name.
_DEPLOYMENT_DEFAULT = "gpt-5-4-nano"
_API_VERSION = "2024-12-01-preview"

#: ⚠️ ITS OWN KEY, NOT THE ROUTER'S. `prompt_cache_key` groups requests that
#: share a prefix, and these share none with the intent classifier — pointing
#: both at `nokvo-intent-router` would bias two different prefixes onto the same
#: backend node and lower both hit rates. Keep it stable: editing the prompts
#: below already invalidates the cache on its own.
_CACHE_KEY = "nokvo-platform-bot"
_CACHE_RETENTION = "24h"

#: Wall-clock ceiling on ONE call, and the turn can make two.
#:
#: ⚠️ THE NUMBER IS THE ROUTER'S, FOR THE ROUTER'S REASON.
#: `app/router/service.py:ROUTE_BUDGET_SECONDS` argues 8s: "well above a healthy
#: call (~2.5-3.5s p50, measured) and well below the point where a diner
#: concludes the thing is broken." That applies harder here — a diner on
#: WhatsApp has no spinner, so there is nothing on their phone that says
#: anything is happening at all, and a slow answer is indistinguishable from a
#: broken bot.
#:
#: ⚠️ AND IT COMPOUNDS, WHICH IS WORTH SAYING RATHER THAN DISCOVERING. A
#: model-gated turn is extract → retrieve → narrate, so the worst case a diner
#: waits is roughly 8 + 8 plus the query — not 8. That is the argument against
#: raising this to "give the model room": the room is paid for twice.
#: Exceeding it is not an error on either call; the parser and the static copy
#: answer instead, which is the same outcome as an outage and reached sooner.
_TIMEOUT_SECONDS = 8.0

#: Room for a JSON object holding four search terms and a two-sentence reply.
#: Azure's TPM limiter charges this whether it is used or not — README §21's
#: first infrastructure fact — so it is a budget, not a maximum worth raising
#: "just in case".
_EXTRACT_MAX_TOKENS = 220
_NARRATE_MAX_TOKENS = 320


#: What a voice note on this number is likely to contain, given to Deepgram as
#: `keyterm` hints.
#:
#: ⚠️ A CURATED LIST, NOT A QUERY, AND THAT IS THE OPPOSITE OF THE RESTAURANT
#: PATH. `app/messaging/inbox.py` hands Deepgram the thirty menu item names of
#: the restaurant being messaged, which is exactly right there: the diner is
#: ordering from one menu and those are the words they will say. This number
#: has no menu. The equivalent query would be "the most common dish names
#: across every restaurant on the platform", which is a cross-tenant aggregate
#: run on the inbound path of a 1 vCPU database to produce a list that barely
#: changes.
#:
#: ⚠️ AND THESE ARE THE WORDS DEEPGRAM ACTUALLY GETS WRONG. Nova-3 handles
#: "pizza" unaided; it does not reliably handle "pesarattu", "haleem" or
#: "gongura", which are the ones a Hyderabad diner says. The list is ordered by
#: how badly the hint is needed, because `voice._params` spends a 400-byte
#: budget in order and silently stops — so the entries most likely to be
#: dropped should be the ones that least need helping.
VOICE_KEYTERMS = [
    "biryani", "haleem", "pesarattu", "gongura", "pulihora", "mirchi ka salan",
    "bagara baingan", "keema", "nihari", "paya", "qubani ka meetha",
    "double ka meetha", "irani chai", "osmania", "dosa", "idli", "vada",
    "upma", "pongal", "thali", "paneer", "korma", "tandoori", "kebab",
    "roti", "naan", "chaat", "shawarma", "momos", "falooda",
]


# --------------------------------------------------------------------- gate

#: Words that make a message a question rather than a dish name, across the
#: five registers this surface answers in. Latin entries are matched after
#: `fold`; the Indic ones are matched against the raw text, which is where they
#: survive.
_ASKING_LATIN = frozenset(
    """
    what which who how why when where whats what's hows how's
    good best better nice recommend recommended suggest suggestion
    anything something nothing anywhere somewhere open closed
    kya kaise kaisa kahan kaun kitna kitne konsa kaunsa acha accha achha
    batao bata suggest karo chahiye chaiye milega milta
    emi ela ekkada evaru enta emaina edaina cheppu manchi
    ela unnai unnaya kavali kavalani
    """.split()
)
_ASKING_INDIC = ("क्या", "कैसे", "कहाँ", "कहां", "कौन", "कितना", "अच्छा",
                 "ఏమి", "ఎలా", "ఎక్కడ", "ఎవరు", "ఎంత", "మంచి", "కావాలి")

#: Past this many words a message is a sentence, not a dish name. Two words
#: covers "chicken biryani" and "masala dosa"; three starts to be prose.
_DISH_NAME_MAX_WORDS = 2

#: Somebody saying hello, in the five registers and the ways people actually
#: type them.
#:
#: ⚠️ THIS EXISTS BECAUSE "hi" WAS THE ONE MESSAGE THE FRONT DOOR MUST GET
#: RIGHT AND THE ONE IT GOT MOST WRONG. Two separate faults met on it:
#:
#:   * `needs_model` sent it to a model, because "hi" folds to a single
#:     stopword and so produces an empty craving — which the gate reads as "the
#:     parser found nothing, ask the model". The model answered `chat` with a
#:     sentence, and the handler sent that sentence as PLAIN TEXT. The three
#:     buttons — the only way into the product from this number — were gone
#:     from the very first message a stranger ever receives.
#:   * "namaste" is not in `query.STOPWORDS`, so it survived as a search TERM.
#:     A diner who said hello in Hindi was answered with "*namaste* — good
#:     shout, share your location and I'll find who does it best near you."
#:
#: Both are now answered before either mechanism runs. A greeting is the one
#: message whose correct reply is fixed, known in advance, and carries buttons,
#: so it should cost nothing and vary in nothing.
_GREETING_WORDS = frozenset(
    """
    hi hii hiii hey heyy hello helo hllo hlo yo start menu begin
    good morning afternoon evening night day
    there bro bruh boss anna akka bhai bhaiya yaar dude sir madam
    namaste namaskar namaskaram namaskaaram vanakkam salaam salam
    assalamualaikum walaikumsalam adaab
    """.split()
)
#: Whole messages, matched before folding — these are greetings in scripts
#: `_GREETING_WORDS` cannot hold.
_GREETING_INDIC = frozenset(
    """
    नमस्ते नमस्कार हैलो हेलो हाय सलाम आदाब
    నమస్తే నమస్కారం హలో హాయ్ సలాం
    """.split()
)

#: Past this, a message that opens with a greeting is not only a greeting.
#: "hi there" is two; "hi what is good near me" has to reach the model.
_GREETING_MAX_WORDS = 3


def is_greeting(text: str) -> bool:
    """Is this message nothing but somebody saying hello?

    ⚠️ EVERY WORD MUST BE A GREETING, NOT MERELY ONE OF THEM. "hi, what's good
    near you?" opens with a greeting and is a question, and a check that fired
    on the first word would answer it with the buttons and never read the rest.
    """
    raw = (text or "").strip()
    if not raw:
        return False

    if raw.strip(" .,!?-…") in _GREETING_INDIC:
        return True

    words = fold(raw).split()
    if not words or len(words) > _GREETING_MAX_WORDS:
        return False
    return all(word in _GREETING_WORDS for word in words)


def has_indic(text: str) -> bool:
    """Devanagari or Telugu anywhere in the message.

    The single most reliable signal that the parser is about to fail, because
    it cannot fail visibly: the tokens survive `fold`, reach the database, and
    match nothing. See point 2 in the module docstring.
    """
    return bool(lang.NON_LATIN.search(text or ""))


def needs_model(text: str, craving: Craving) -> bool:
    """Whether this message is beyond what `query.parse` can honestly read.

    ⚠️ BIASED TOWARDS THE FREE PATH, AND THE BIAS IS THE COST ARGUMENT. A
    message that looks like somebody naming a dish is answered by the parser
    for nothing, which is what `query.py` was written for and remains good at.
    Everything else — a question, a mood, anything in Indic script, anything
    long enough to be a sentence — goes to the model, because those are the
    three shapes the parser gets confidently wrong rather than visibly wrong.
    """
    raw = (text or "").strip()
    if not raw:
        return False  # An empty message is a greeting, not a question.

    # ⚠️ BEFORE THE INDIC CHECK, OR "నమస్కారం" BUYS A MODEL CALL TO BE TOLD IT
    # IS A GREETING. The reply to hello is fixed and hand-written in every
    # register; there is nothing for a model to add and a button layout for it
    # to lose. See `is_greeting`.
    if is_greeting(raw):
        return False

    if has_indic(raw):
        return True

    folded = fold(raw)
    words = folded.split()
    if any(word in _ASKING_LATIN for word in words):
        return True
    if any(marker in raw for marker in _ASKING_INDIC):
        return True
    if "?" in raw:
        return True
    if len(words) > _DISH_NAME_MAX_WORDS:
        return True

    # Short, Latin, no question words: "biryani", "masala dosa". The parser is
    # the right answer — but only if it actually read something out of it.
    # A two-word message it could not read is still a message worth a model.
    return craving.is_empty()


# ------------------------------------------------------------ what came back

@dataclass(frozen=True, slots=True)
class Understood:
    """What the model made of one message.

    `kind` decides the whole reply shape, so it is three values rather than a
    taxonomy: this surface can look kitchens up, say something, or point a
    restaurant owner at signup. A fourth would need a fourth branch in
    `handler.py`, which is the cost of adding one.
    """

    #: "find" — wants kitchens. "chat" — wants a sentence. "owner" — is a
    #: restaurant, not a diner.
    kind: str
    craving: Craving
    #: Set only for `chat` and `owner`, where there is nothing to retrieve and
    #: therefore nothing to narrate afterwards. One call instead of two.
    reply: str = ""


_EXTRACT_SYSTEM = """You read one WhatsApp message sent to NOKVO Dine, a service that finds nearby restaurants in India, and return JSON only.

The diner may write in English, Hindi (Devanagari), Telugu (Telugu script), romanised Hinglish, or romanised Tenglish. Read all of them.

Return exactly this shape:
{"kind": "find" | "chat" | "owner",
 "terms": ["..."],
 "veg": true | false | null,
 "max_price": <rupees as an integer> | null,
 "spice": "hot" | "mild" | null,
 "reply": "..."}

kind:
  "find"  - they want food, a dish, a cuisine, or a recommendation, INCLUDING
            when they phrase it as a question ("what's good near me?",
            "anywhere open now?", "something for a first date"). This is the
            common case. Default to it whenever food is involved at all.
  "chat"  - a greeting, thanks, a question about what NOKVO is, or anything
            off topic. Nothing to look up.
  "owner" - they run a restaurant and want to list it, or they are asking how
            to join as a business. Not a diner.

terms - ONLY for kind "find". At most 4 dish or cuisine words, ROMANISED INTO
  LATIN LETTERS even when the message was in Telugu or Devanagari script, and
  spelled the way an Indian restaurant menu in English would spell them
  ("biryani", "dosa", "haleem", "paneer", "chinese", "pizza"). These are
  matched against menu text, so a word no menu would print is worse than no
  word at all. Return [] when the message names a mood rather than a dish and
  the mood is fully captured by veg / max_price / spice.

veg - true if they asked for vegetarian, vegan or shakahari food. false if
  they asked for non-veg or named a meat. null if they did not say.

max_price - a per-person or per-dish ceiling in rupees if they gave one.
  A bare number is NOT a ceiling: "biryani for 400" might be four hundred
  people. null unless they clearly meant money.

spice - "hot" if they want it spicy, "mild" if they asked to avoid it.
  "not too spicy" is "mild". null if they did not say.

reply - ONLY for kind "chat" and "owner". One or two warm, short sentences,
  written in the SAME language and script the diner used. Empty string for
  "find" - something else answers those. Never promise a specific restaurant,
  price, or delivery time. Never claim to have searched anything."""


_NARRATE_SYSTEM = """You write one short WhatsApp message for NOKVO Dine, which has just searched for restaurants near a diner in India.

You are given the diner's message and the kitchens that were actually found. Write the reply.

Rules, in order of importance:
1. Name ONLY kitchens from the list you are given. Never invent one, never add
   one you remember, never imply there are others you have not listed.
2. Never invent a dish, a price, a rating, a delivery time or an opening hour.
   If it is not in the list, it does not exist.
3. If the list is empty, say plainly that nothing was found nearby yet and
   suggest naming a different dish. Do not apologise twice and do not offer to
   widen the search.
4. Answer the question they actually asked. If they asked "anywhere open now?",
   lead with what is open. If they asked what is good for an occasion, say why
   one of these suits it, using only the facts given.
5. Two or three sentences before the list. No preamble, no "I'd be happy to".
6. Do not repeat the kitchen list itself - it is sent separately. Refer to the
   names, do not tabulate them.

Write in the language and script named in the LANGUAGE line. That instruction
outranks the language of these rules."""


# ------------------------------------------------------------------- the call

def _deployment() -> str:
    """The nano deployment, from the router's config where possible."""
    try:
        from app.router.config import get_config

        configured = get_config().classifier.get("llm", {}).get("deployment")
        if configured:
            return str(configured)
    except Exception:  # noqa: BLE001 — a config problem must not stop the bot
        pass
    return _DEPLOYMENT_DEFAULT


async def _call(messages: list[dict], max_tokens: int, *, what: str):
    """One completion, or None. Never raises.

    Returns `(content, attempt)` so the caller can hand the attempt to
    `app/chat/accounting.py` and have this surface's spend land in `llm_calls`
    beside every other model call — which is what makes `app/core/limits.py`'s
    daily cap cover the front door without a second counter.
    """
    from app.chat.dispatcher import Attempt

    endpoint = os.environ.get("AZURE_AI_ENDPOINT", "")
    api_key = os.environ.get("AZURE_AI_API_KEY", "")
    if not endpoint or not api_key:
        log.warning("AZURE_AI_ENDPOINT / AZURE_AI_API_KEY unset; %s skipped", what)
        return None, None

    deployment = _deployment()
    url = (
        f"{endpoint.rstrip('/')}/openai/deployments/{deployment}"
        f"/chat/completions?api-version={_API_VERSION}"
    )
    body = {
        "messages": messages,
        "response_format": {"type": "json_object"} if what == "extract" else None,
        # nano is in the gpt-5 family, which rejects `max_tokens` and
        # `temperature` with a hard 400 — see `router/classifiers/llm.py`.
        "max_completion_tokens": max_tokens,
        "prompt_cache_key": _CACHE_KEY,
        "prompt_cache_retention": _CACHE_RETENTION,
    }
    body = {key: value for key, value in body.items() if value is not None}

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            response = await client.post(
                url,
                headers={"api-key": api_key, "Content-Type": "application/json"},
                json=body,
            )
        elapsed = (time.perf_counter() - started) * 1000
        if response.status_code != 200:
            log.warning(
                "%s HTTP %s: %s", what, response.status_code, response.text[:200]
            )
            return None, Attempt(
                model="nano", deployment=deployment,
                status=response.status_code, error=f"http {response.status_code}",
                latency_ms=elapsed,
            )
        payload = response.json()
        usage = payload.get("usage") or {}
        content = payload["choices"][0]["message"]["content"]
        return str(content or ""), Attempt(
            model="nano", deployment=deployment, status=200,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            latency_ms=elapsed,
        )
    except (httpx.HTTPError, TimeoutError) as exc:
        log.warning("%s unreachable: %s", what, exc)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        log.warning("%s returned something unreadable: %s", what, exc)
    return None, Attempt(
        model="nano", deployment=deployment, status=None, error="unavailable",
        latency_ms=(time.perf_counter() - started) * 1000,
    )


async def _record(attempt, kind: str) -> None:
    """Put this call in `llm_calls`, off the diner's path.

    ⚠️ `intent` CARRIES THE SURFACE, NOT A ROUTER LABEL. Nothing here runs the
    intent taxonomy, so writing one of its values would make cost analysis
    attribute front-door spend to restaurant intents. A `platform_bot:` prefix
    keeps the two separable in the one query the table exists to answer.
    """
    if attempt is None:
        return
    try:
        from app.chat import accounting
        from types import SimpleNamespace

        await accounting.record(
            [attempt],
            SimpleNamespace(
                intent=f"platform_bot:{kind}", source="platform_bot",
                latency_ms=None,
            ),
        )
    except Exception:  # noqa: BLE001 — the diner already has their answer
        log.exception("could not record a platform bot model call")


# ----------------------------------------------------------------- extraction

def _clean_terms(raw: object) -> tuple[str, ...]:
    """The model's search terms, reduced to what a menu could hold.

    ⚠️ INDIC SCRIPT IS DROPPED HERE EVEN THOUGH THE PROMPT ASKS FOR LATIN. The
    whole reason this module exists is that native-script tokens reach the
    database and match nothing while looking like a working search, and a
    prompt cannot make a model deterministic — `app/chat/language.py` makes
    exactly this argument for `violates_script` and verifies rather than
    trusts. Same rule, same reason, one layer down.
    """
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        term = fold(item).strip()
        if len(term) < 3 or term.isdigit() or has_indic(term):
            continue
        if term not in out:
            out.append(term)
        if len(out) == MAX_TERMS:
            break
    return tuple(out)


def _parse_extract(content: str) -> Understood | None:
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    kind = data.get("kind")
    if kind not in {"find", "chat", "owner"}:
        # An unreadable kind is not a reason to guess. Falling through to the
        # parser answers with the old behaviour, which is a known quantity.
        return None

    price = data.get("max_price")
    max_price_paise = None
    if isinstance(price, (int, float)) and 0 < price <= 100_000:
        max_price_paise = int(price) * 100

    veg = data.get("veg")
    spice = data.get("spice")
    reply = data.get("reply")

    return Understood(
        kind=str(kind),
        craving=Craving(
            terms=_clean_terms(data.get("terms")),
            veg=veg if isinstance(veg, bool) else None,
            max_price_paise=max_price_paise,
            spice=spice if spice in {"hot", "mild"} else None,
        ),
        reply=str(reply).strip()[:900] if isinstance(reply, str) else "",
    )


async def understand(db, text: str, detected: str) -> Understood | None:
    """What the diner meant, or None to fall back to the parser.

    `detected` is `router.normalize.detect_language`'s tag, passed on rather
    than re-derived — `app/chat/language.py:instruction` argues the case: the
    language is already known, and asking a model to work it out again
    sometimes gets a different answer than we did.
    """
    if not await limits.within_daily_budget(db):
        # ⚠️ THE CAP TAKES THE PROSE, NOT THE PRODUCT, which is the same
        # bargain `app/chat/api.py` strikes at its own ceiling. Returning None
        # sends the diner down the parser path — worse answers, but answers.
        log.warning("daily token cap reached; the front door is on the parser")
        return None

    content, attempt = await _call(
        [
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {
                "role": "user",
                "content": f"{lang.instruction(detected)}\n\nMESSAGE: {text}",
            },
        ],
        _EXTRACT_MAX_TOKENS,
        what="extract",
    )
    await _record(attempt, "extract")
    if content is None:
        return None

    understood = _parse_extract(content)
    if understood is None:
        return None
    # A romanised register that came back in Indic script is corrected the same
    # way every other surface corrects it: by noticing, not by hoping.
    if understood.reply and lang.violates_script(understood.reply, detected):
        log.info("front-door reply violated %s script; dropping the prose", detected)
        understood = Understood(understood.kind, understood.craving, "")
    return understood


# ------------------------------------------------------------------ narration

def _facts(picks: list, radius_km: float) -> str:
    """The kitchens, as the only thing the model is allowed to name."""
    if not picks:
        return f"KITCHENS FOUND WITHIN {radius_km:g} KM: none"
    lines = [f"KITCHENS FOUND WITHIN {radius_km:g} KM, best first:"]
    for pick in picks:
        parts = [pick.name]
        if pick.distance_km is not None:
            parts.append(f"{pick.distance_km:g} km away")
        if pick.cuisine:
            parts.append(str(pick.cuisine))
        if pick.open_now is True:
            parts.append("open now")
        elif pick.open_now is False:
            parts.append("closed now")
        if pick.matched:
            parts.append("serves " + ", ".join(pick.matched))
        lines.append("- " + "; ".join(parts))
    return "\n".join(lines)


async def narrate(
    db, text: str, detected: str, picks: list, radius_km: float
) -> str:
    """A sentence or two answering what was asked, or "" for the static copy.

    ⚠️ RUN ONLY WHEN THE MODEL ALREADY READ THE MESSAGE. `handler.py` calls
    this on the understood path and never on the parser path, so a bare
    "biryani" still gets the deterministic `copy.picks_body` heading and costs
    one call, not two.
    """
    if not await limits.within_daily_budget(db):
        return ""

    content, attempt = await _call(
        [
            {"role": "system", "content": _NARRATE_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"{lang.instruction(detected)}\n\n"
                    f"{_facts(picks, radius_km)}\n\n"
                    f"DINER SAID: {text}"
                ),
            },
        ],
        _NARRATE_MAX_TOKENS,
        what="narrate",
    )
    await _record(attempt, "narrate")
    if not content:
        return ""

    answer = content.strip()
    if lang.violates_script(answer, detected):
        log.info("narration violated %s script; using the static copy", detected)
        return ""
    # Meta's text body ceiling is 4096 and `copy.picks_body` needs most of it
    # for the kitchens themselves.
    return answer[:700]
