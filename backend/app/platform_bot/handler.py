"""The bot on NOKVO's own number.

⚠️ NO MODEL CALL, ANYWHERE IN HERE, AND THAT SURVIVED THE RECOMMENDER. The
front door now reads a craving out of a sentence, which is exactly the job an
LLM would be reached for — and `app/discovery/query.py` already refuses that
call twice on cost grounds (README §2, §32) for the surface this one borrows
from. `parse()` runs in microseconds, costs nothing, and is exhaustively
testable. A sentence it cannot read comes back empty and the diner is asked
what they want, which is what a model would have to do anyway when it guessed
wrong — only silently, and for money. The restaurant agents are where a model
earns its place; the front door still is not.

⚠️ AND IT IS NOT A RESTAURANT. `app/api/webhooks.py` reaches this only for a
number that resolves to NO tenant and matches `platform_phone_number_id`, so
nothing here can touch a restaurant's orders, cart, or menu. It reads the
sender's `wa_id`, the words they sent and the pin they chose to share, and it
writes nothing at all — see `app/platform_bot/recommend.py` for how a
recommender manages that, and what it costs.

WHAT REPLACED WHAT. Until now this number ran the stdlib ordering demo
(`webhook.py` -> `agent.py`, "Welcome to Spice Route Kitchen"). README §6 kept
that frozen because it was the code path a Meta reviewer might re-test; App
Review was approved on 2026-08-26, so the number is free to become what the
product always described: the central discovery bot. See README §65.
"""

from __future__ import annotations

import logging

from app.channels import payloads
from app.channels.base import Channel, SendError
from app.core.db import SessionLocal
from app.discovery.query import parse
from app.platform_bot import copy, recommend
from app.platform_bot.links import discover_url, history_url

log = logging.getLogger("nokvo.platform_bot")

#: The two button ids. Namespaced so they can never collide with the cart and
#: menu ids in `app/chat/render.py` — those travel on a restaurant's number and
#: these on NOKVO's, but one shared prefix would make that separation an
#: accident rather than a rule.
DISCOVER = "nokvo:discover"
ORDERS = "nokvo:orders"
#: The third and last button slot. `recommend.REC` ids are namespaced under the
#: same `nokvo:` prefix for the reason above, but they are MINTED rather than
#: fixed — each one carries a pin — so they are not constants here.
NEARBY = "nokvo:nearby"


def greeting() -> dict:
    """One message: who this is, and the two things it does.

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
        copy.GREETING,
        [
            {"id": NEARBY, "title": copy.NEARBY_BUTTON},
            {"id": DISCOVER, "title": copy.DISCOVER_BUTTON},
            {"id": ORDERS, "title": copy.ORDERS_BUTTON},
        ],
        header=copy.HEADER,
    )


def reply_for(reply_id: str | None, wa_id: str) -> list[dict]:
    """What to send back. Pure, so the whole bot is testable without a network.

    ⚠️ ANYTHING UNRECOGNISED GREETS. A diner who types "hi", or "menu", or
    nothing intelligible, gets the two buttons rather than an apology — the
    greeting IS the fallback, because there is nothing else this number can
    usefully do and a bot that says "I didn't understand" while holding two
    buttons is just being difficult.
    """
    if reply_id == DISCOVER:
        return [payloads.text("", copy.discover_body(discover_url()))]
    if reply_id == ORDERS:
        # ⚠️ MINTED PER TAP, NEVER CACHED. The token expires within the hour
        # and a diner who comes back tomorrow must get a live link, not a dead
        # one — see `links.py` on why a short life stands in for revocation.
        return [payloads.text("", copy.orders_body(history_url(wa_id)))]
    return [greeting()]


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
    """What the diner typed, or the title of what they tapped.

    Mirrors `app/api/webhooks.py:message_text` — an interactive reply carries
    the diner-visible TITLE, and that is the string a craving is parsed out of,
    because it is the one the diner believes they said.
    """
    if message.get("type") == "text":
        return str((message.get("text") or {}).get("body") or "").strip()
    interactive = message.get("interactive") or {}
    for shape in ("button_reply", "list_reply"):
        reply = interactive.get(shape) or {}
        if reply.get("title"):
            return str(reply["title"]).strip()
    return ""


async def _recommend(wa_id: str, lat: float, lng: float, text: str) -> list[dict]:
    """Kitchens near a pin, or a plain apology — never an exception.

    ⚠️ ITS OWN SESSION, OPENED HERE. `handle` is called from the webhook's
    no-tenant branch, which holds a session scoped to routing and resolves no
    restaurant; borrowing it would tie the front door's reads to a transaction
    opened for a different purpose. Discovery is read-only, so a session of its
    own costs nothing and cannot contend with a restaurant's order writes.
    """
    try:
        async with SessionLocal() as db:
            return await recommend.answer(
                db, wa_id=wa_id, lat=lat, lng=lng, text=text
            )
    except Exception as exc:  # noqa: BLE001 - a diner must still get an answer
        log.exception("recommendation failed for %s: %s", wa_id, exc)
        return [payloads.text("", copy.nothing_nearby(0))]


async def replies_for(message: dict, wa_id: str) -> list[dict]:
    """Everything the bot might say, for one inbound message.

    The order of these branches is the whole dispatch, and it runs from most
    specific to least: a pin, then a tapped row that carries a pin, then a
    request for one, then the static links, then the greeting that catches
    everything else.
    """
    # ⚠️ A MESSAGE THAT IS NOT A DICT IS STILL A MESSAGE THIS MUST SURVIVE.
    # `handle`'s contract is that nothing escapes to the webhook, and the
    # cheapest place to honour it is before the first `.get` rather than in an
    # except clause that would also swallow real faults below.
    if not isinstance(message, dict):
        message = {}

    pin = location_of(message)
    if pin is not None:
        # ⚠️ NO CRAVING TRAVELS WITH A PIN. WhatsApp sends the location in a
        # message of its own, so whatever was typed before it is gone by now —
        # `recommend.py` sets out why nothing here remembers it. An empty
        # craving is answered by the pin-only retrieval, and the list that
        # comes back carries these coordinates so the next question is a tap.
        return await _recommend(wa_id, pin[0], pin[1], "")

    tapped = reply_id(message)
    carried = recommend.decode(tapped)
    if carried is not None:
        lat, lng, term = carried
        return await _recommend(wa_id, lat, lng, term)

    if tapped == NEARBY:
        return [payloads.location_request("", copy.ASK_LOCATION)]

    if tapped in (DISCOVER, ORDERS):
        return reply_for(tapped, wa_id)

    # A typed sentence with a craving in it earns a location request; one
    # without gets the greeting, which `reply_for` documents as the fallback.
    craving = parse(words_of(message))
    if not craving.is_empty():
        return [
            payloads.location_request(
                "", copy.ask_location_for(" ".join(craving.terms))
            )
        ]

    return reply_for(tapped, wa_id)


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
