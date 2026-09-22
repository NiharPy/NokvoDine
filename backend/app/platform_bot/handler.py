"""The bot on NOKVO's own number.

⚠️ THERE IS A MODEL CALL IN HERE NOW, AND THIS DOCSTRING USED TO SAY THERE
NEVER WOULD BE. The old text is worth quoting rather than deleting, because
most of it is still true and it is the reason the new path is gated as
narrowly as it is:

    "`parse()` runs in microseconds, costs nothing, and is exhaustively
     testable. A sentence it cannot read comes back empty and the diner is
     asked what they want, which is what a model would have to do anyway when
     it guessed wrong — only silently, and for money. The restaurant agents are
     where a model earns its place; the front door still is not."

What that missed is set out at length in `app/platform_bot/understand.py`, and
it comes to one thing: the front door's failures were not empty, they were
CONFIDENT. "What's good for a first date?" parsed to the term `date` and
searched menus for it. A Telugu sentence survived folding intact and was handed
to a LIKE query against Latin menu names, so the diner was told "nothing within
5 km of you just yet" — the market blamed for a parser's limit. Neither reaches
the "comes back empty, so ask" escape hatch the argument rested on.

So the parser still answers what it is good at, and `understand.needs_model`
is the gate: a tapped row or a bare dish name never reaches a model and costs
exactly what it always cost. A question, a mood, or anything in Indic script
does.

⚠️ AND IT IS STILL NOT A RESTAURANT. `app/api/webhooks.py` reaches this only
for a number that resolves to NO tenant and matches `platform_phone_number_id`,
so nothing here can touch a restaurant's orders, cart, or menu. What it reads
is the sender's `wa_id`, the words they sent, and the pin they chose to share.

⚠️ WHAT IT WRITES CHANGED, AND THAT IS THE OTHER REVERSAL. This module used to
write "nothing at all". It now holds a pin, a craving and a register in Redis
for ten minutes — see `app/platform_bot/memory.py` for why that became
unavoidable the moment voice notes worked, and for the mechanism that keeps it
defensible. It fails open to statelessness, so the old behaviour is a
configuration rather than a lost one.

WHAT REPLACED WHAT. Until 2026-08-26 this number ran the stdlib ordering demo
(`webhook.py` -> `agent.py`, "Welcome to Spice Route Kitchen"). README §6 kept
that frozen because it was the code path a Meta reviewer might re-test; App
Review was approved, so the number became what the product always described:
the central discovery bot. See README §65, and §157 for this change.
"""

from __future__ import annotations

import logging

from app.channels import payloads
from app.channels.base import Channel, SendError
from app.core.config import settings
from app.core.db import SessionLocal
from app.discovery.query import Craving, parse
from app.platform_bot import copy, memory, recommend, understand
from app.platform_bot.links import discover_url, history_url, signup_url
from app.router.normalize import detect_language

log = logging.getLogger("nokvo.platform_bot")

#: The two static button ids. Namespaced so they can never collide with the
#: cart and menu ids in `app/chat/render.py` — those travel on a restaurant's
#: number and these on NOKVO's, but one shared prefix would make that
#: separation an accident rather than a rule.
DISCOVER = "nokvo:discover"
ORDERS = "nokvo:orders"
#: The third and last button slot. `recommend.REC` ids are namespaced under the
#: same `nokvo:` prefix for the reason above, but they are MINTED rather than
#: fixed — each one carries a pin — so they are not constants here.
NEARBY = "nokvo:nearby"


def greeting(language: str | None = None, *, body: str = "") -> dict:
    """One message: who this is, and the three things it does.

    `body` replaces the hand-written greeting text — and only the text. It is
    how an off-topic question gets an actual answer without losing the buttons
    underneath it; see the `chat` branch in `_typed`. Empty on every other path,
    which is every path a stranger's first message takes.

    ⚠️ ONE MESSAGE, NOT TWO. A greeting followed by a separate "what would you
    like?" is two notifications for one thought, and on a phone the second
    arrives while the first is still being read. The question is the body of
    the message that carries the buttons.

    ⚠️ THREE BUTTONS, WHICH IS ALL Meta ALLOWS. `whatsapp_api.py` documents
    that the interactive types truncate SILENTLY past their limits, so there is
    no fourth slot and anything added later has to take a slot from something
    here. "Near me" holds the first one because it is the only one of the three
    that answers the question without leaving WhatsApp.
    """
    return payloads.buttons(
        "",  # `render.addressed` fills `to`, exactly as the cart path does.
        body or copy.greeting(language),
        [
            {"id": NEARBY, "title": copy.nearby_button(language)},
            {"id": DISCOVER, "title": copy.discover_button(language)},
            {"id": ORDERS, "title": copy.orders_button(language)},
        ],
        header=copy.HEADER,
    )


def reply_for(
    reply_id: str | None, wa_id: str, language: str | None = None
) -> list[dict]:
    """What to send back for a static tap.

    ⚠️ ANYTHING UNRECOGNISED GREETS. A diner who types "hi", or nothing
    intelligible, gets the buttons rather than an apology — the greeting IS the
    fallback, because a bot that says "I didn't understand" while holding three
    buttons is just being difficult.
    """
    if reply_id == DISCOVER:
        return [payloads.text("", copy.discover_body(discover_url(), language))]
    if reply_id == ORDERS:
        # ⚠️ MINTED PER TAP, NEVER CACHED. The token expires within the hour
        # and a diner who comes back tomorrow must get a live link, not a dead
        # one — see `links.py` on why a short life stands in for revocation.
        return [payloads.text("", copy.orders_body(history_url(wa_id), language))]
    return [greeting(language)]


def reply_id(message: dict) -> str | None:
    """The payload id behind an interactive reply, if there is one.

    ⚠️ A COPY OF `app/api/webhooks.py:reply_id`, AND THE DUPLICATION IS THE
    CHEAPER SIDE OF THE TRADE. That module imports this one — the webhook
    dispatches to the platform bot — so importing it back would close the
    circle at import time. Six lines of well-understood dict access is a
    smaller cost than the indirection needed to share them, and
    `tests/platform_bot/test_recommend.py` pins the two to the same behaviour
    so a change to one cannot silently pass here.
    """
    if message.get("type") != "interactive":
        return None
    interactive = message.get("interactive") or {}
    reply = interactive.get(interactive.get("type") or "", {}) or {}
    return reply.get("id") or None


def location_of(message: dict) -> tuple[float, float] | None:
    """The pin, when the diner shared one.

    ⚠️ `app/api/webhooks.py:message_text` DROPS LOCATION MESSAGES and is right
    to: on a restaurant's number a pin is not an order and routing it to the
    LLM would spend a call on it. This number is the one place a pin is the
    whole point, so it is read here rather than by widening that function.
    """
    if message.get("type") != "location":
        return None
    pin = message.get("location") or {}
    try:
        lat = float(pin["latitude"])
        lng = float(pin["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return lat, lng


def words_of(message: dict) -> str:
    """What the diner typed, said, or tapped the title of.

    Mirrors `app/api/webhooks.py:message_text` — an interactive reply carries
    the diner-visible TITLE, and that is the string a craving is parsed out of,
    because it is the one the diner believes they said.

    ⚠️ A TRANSCRIBED VOICE NOTE ARRIVES HERE AS A TEXT MESSAGE and is
    deliberately indistinguishable from a typed one. `app/messaging/inbox.py`
    rewrites the audio message into `{"type": "text", "_source": "voice"}`
    before anything in this module sees it, which is the same shape the
    restaurant path has used since voice ordering shipped. Nothing below needs
    to know how the words arrived, and a branch that knew would be a branch
    that could disagree with the one on the restaurant side.
    """
    if message.get("type") == "text":
        return str((message.get("text") or {}).get("body") or "").strip()
    interactive = message.get("interactive") or {}
    for shape in ("button_reply", "list_reply"):
        reply = interactive.get(shape) or {}
        if reply.get("title"):
            return str(reply["title"]).strip()
    return ""


async def _recommend(
    db,
    wa_id: str,
    lat: float,
    lng: float,
    craving: Craving,
    *,
    language: str | None = None,
    said: str = "",
) -> list[dict]:
    """Kitchens near a pin, or a plain apology — never an exception.

    `said` is the diner's own words, and passing them is what turns a list into
    an answer: `recommend.answer` narrates over the picks only when it has both
    the question and a register to answer it in. An empty `said` takes the
    deterministic heading and costs no second model call, which is the tapped
    and dish-name path.
    """
    try:
        return await recommend.answer(
            db,
            wa_id=wa_id,
            lat=lat,
            lng=lng,
            craving=craving,
            language=language,
            said=said,
        )
    except Exception as exc:  # noqa: BLE001 - a diner must still get an answer
        log.exception("recommendation failed for %s: %s", wa_id, exc)
        return [
            payloads.text(
                "", copy.nothing_nearby(settings.platform_radius_km, language)
            )
        ]


async def _typed(db, wa_id: str, said: str, tapped: str | None) -> list[dict]:
    """A sentence, a voice note, or a dish name — the path the model gates.

    The order here is the whole of the new behaviour:

      1. Detect the register once, from the words themselves.
      2. Parse mechanically. Free, and right for a dish name.
      3. Ask the model ONLY if `needs_model` says the parse cannot be trusted.
      4. Remember whatever was learned, so a pin arriving next can use it.
      5. Answer with a pin if we have one, ask for one if we do not.
    """
    language = detect_language(said) if said else None

    # ⚠️ HELLO IS ANSWERED BEFORE ANYTHING ELSE RUNS, AND BEFORE `parse`.
    # Two faults met on this one message and both are cut off here rather than
    # patched downstream:
    #
    #   * it reached a model, which answered `chat` with a sentence that was
    #     sent as plain text — so the three buttons, the only way into the
    #     product from this number, were missing from the first message a
    #     stranger ever receives;
    #   * "namaste" is not in `query.STOPWORDS`, so it survived `parse` as a
    #     search TERM and a diner who said hello in Hindi was told
    #     "*namaste* — good shout, share your location".
    #
    # The reply to a greeting is fixed, hand-written per register, and carries
    # the buttons. It should cost nothing and vary in nothing.
    if understand.is_greeting(said):
        await memory.remember(wa_id, language=language)
        return [greeting(language)]

    craving = parse(said)
    kind = "find"
    prose = ""

    if understand.needs_model(said, craving):
        understood = await understand.understand(db, said, language or "und")
        if understood is not None:
            kind = understood.kind
            prose = understood.reply
            # ⚠️ THE MODEL'S CRAVING WINS ONLY WHEN IT FOUND SOMETHING. A
            # `find` it could not extract terms from still has the parser's
            # constraints — "something under 400" is a real craving the regex
            # reads perfectly well — and discarding those to honour an empty
            # extraction would make the model call a downgrade.
            if kind == "find" and not understood.craving.is_empty():
                craving = understood.craving

    if kind == "owner":
        # Nothing to remember: they are not a diner and the next message from
        # them is a different conversation.
        return [payloads.text("", copy.owner_body(signup_url(), language))]

    if kind == "chat":
        await memory.remember(wa_id, language=language)
        # ⚠️ THE BUTTONS TRAVEL WITH IT, WHATEVER THE MODEL SAID. This branch
        # used to send `prose` as a plain text message, which quietly removed
        # the only three routes into the product from a reply the diner was
        # most likely to be reading first. A `chat` is by definition a message
        # with nothing to retrieve, so an answer with no next step is a dead
        # end — and `reply_for` has always documented the greeting as the
        # fallback precisely because a bot holding three buttons should offer
        # them rather than explain itself.
        #
        # The model's sentence replaces the BODY when it has one, so an
        # off-topic question is actually answered; the buttons underneath are
        # not its to spend.
        return [greeting(language, body=prose)]

    await memory.remember(wa_id, craving=craving, language=language)

    # ⚠️ THE REMEMBERED PIN IS WHAT MAKES A TYPED CRAVING WORK AT ALL AFTER A
    # SHARE. `recommend.py` documented the gap this closes: "a craving the
    # diner TYPES after sharing a pin cannot be paired with it — that path
    # re-asks for the pin, and on a phone that reads as a nag."
    known = await memory.recall(wa_id)
    if known.pin is not None:
        return await _recommend(
            db,
            wa_id,
            known.pin[0],
            known.pin[1],
            craving,
            language=language,
            said=said,
        )

    if not craving.is_empty():
        return [
            payloads.location_request(
                "", copy.ask_location_for(" ".join(craving.terms), language)
            )
        ]

    # A `find` with no craving and no pin is somebody who has said they are
    # hungry and nothing more. Asking for the pin first is the wrong order —
    # the greeting asks the cheaper question.
    return reply_for(tapped, wa_id, language)


async def replies_for(message: dict, wa_id: str) -> list[dict]:
    """Everything the bot might say, for one inbound message.

    The order of these branches is the whole dispatch, and it runs from most
    specific to least: a pin, then a tapped row that carries a pin, then a
    request for one, then the static links, then the words — typed or spoken —
    and finally the greeting that catches everything else.

    ⚠️ ONE SESSION FOR THE TURN, OPENED HERE. It used to be opened inside the
    recommendation branch, on the argument that borrowing the webhook's routing
    session would tie discovery reads to a transaction opened for another
    purpose. That argument still holds and this still does not borrow it — but
    the turn now needs a session in two places (the spend cap in
    `understand.py` and the retrieval in `recommend.py`), and two sessions for
    one message is two of twenty-two connections on a cluster that is already
    oversubscribed. Discovery is read-only, so one session cannot contend with
    a restaurant's order writes either way.
    """
    # ⚠️ A MESSAGE THAT IS NOT A DICT IS STILL A MESSAGE THIS MUST SURVIVE.
    # `handle`'s contract is that nothing escapes to the webhook, and the
    # cheapest place to honour it is before the first `.get` rather than in an
    # except clause that would also swallow real faults below.
    if not isinstance(message, dict):
        message = {}

    async with SessionLocal() as db:
        pin = location_of(message)
        if pin is not None:
            # ⚠️ NO CRAVING TRAVELS WITH A PIN — WhatsApp sends the location in
            # a message of its own, so whatever was typed before it is gone
            # from this payload. What is NOT gone, since 2026-09-22, is the
            # memory: the craving the greeting echoed back ("*biryani* — good
            # shout") is recalled here and actually searched for, which is the
            # promise that sentence was making and could not keep.
            await memory.remember(wa_id, pin=pin)
            known = await memory.recall(wa_id)
            return await _recommend(
                db,
                wa_id,
                pin[0],
                pin[1],
                known.craving or Craving(),
                language=known.language,
            )

        tapped = reply_id(message)
        carried = recommend.decode(tapped)
        if carried is not None:
            lat, lng, term = carried
            known = await memory.recall(wa_id)
            # The pin in the id is authoritative over the remembered one: it is
            # the pin printed on the message the diner is looking at.
            await memory.remember(wa_id, pin=(lat, lng))
            return await _recommend(
                db, wa_id, lat, lng, parse(term), language=known.language
            )

        known = await memory.recall(wa_id)

        if tapped == NEARBY:
            return [
                payloads.location_request("", copy.ask_location(known.language))
            ]

        if tapped in (DISCOVER, ORDERS):
            return reply_for(tapped, wa_id, known.language)

        said = words_of(message)
        if not said:
            # An image, a sticker, a contact card, or an audio message that
            # never became a transcript. The greeting is the honest answer and
            # `inbox.py` has already said its own piece about a failed voice
            # note, in the diner's register, before this is reached.
            return [greeting(known.language)]

        return await _typed(db, wa_id, said, tapped)


async def handle(channel: Channel, wa_id: str, message: dict) -> None:
    """Answer one inbound message on the platform number.

    Failures are logged and swallowed: a diner whose greeting could not be sent
    is no worse off for an exception reaching the webhook handler, and the
    handler's contract with Meta is a fast 200 whatever happened.
    """
    from app.chat import render

    try:
        replies = await replies_for(message, wa_id)
        for reply in render.addressed(replies, wa_id):
            await channel.send(reply)
    except SendError as exc:
        log.error("platform bot could not reply to %s: %s", wa_id, exc)
