"""The bot on NOKVO's own number.

⚠️ NO MODEL CALL, ANYWHERE IN HERE, AND THAT IS A DESIGN DECISION. Its entire
job is to greet somebody and hand out one of two links. A model would add a
token bill, a latency budget, a routing tier that can fail, and a way for the
greeting to say something nobody wrote — in exchange for nothing, because there
are exactly two things a diner can want here and both are buttons. The
restaurant agents are where a model earns its place; the front door is not.

⚠️ AND IT IS NOT A RESTAURANT. `app/api/webhooks.py` reaches this only for a
number that resolves to NO tenant and matches `platform_phone_number_id`, so
nothing here can touch a restaurant's orders, cart, or menu. It reads one
thing — the sender's `wa_id` — and writes nothing at all.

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
from app.platform_bot import copy
from app.platform_bot.links import discover_url, history_url

log = logging.getLogger("nokvo.platform_bot")

#: The two button ids. Namespaced so they can never collide with the cart and
#: menu ids in `app/chat/render.py` — those travel on a restaurant's number and
#: these on NOKVO's, but one shared prefix would make that separation an
#: accident rather than a rule.
DISCOVER = "nokvo:discover"
ORDERS = "nokvo:orders"


def greeting() -> dict:
    """One message: who this is, and the two things it does.

    ⚠️ ONE MESSAGE, NOT TWO. A greeting followed by a separate "what would you
    like?" is two notifications for one thought, and on a phone the second
    arrives while the first is still being read. The question is the body of
    the message that carries the buttons.

    ⚠️ TWO BUTTONS, AND Meta ALLOWS THREE. `whatsapp_api.py` documents that the
    interactive types truncate SILENTLY past their limits, so the third slot is
    the whole budget for anything added later.
    """
    return payloads.buttons(
        "",  # `render.addressed` fills `to`, exactly as the cart path does.
        copy.GREETING,
        [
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


async def handle(channel: Channel, wa_id: str, reply_id: str | None) -> None:
    """Answer one inbound message on the platform number.

    Failures are logged and swallowed: a diner whose greeting could not be sent
    is no worse off for an exception reaching the webhook handler, and the
    handler's contract with Meta is a fast 200 whatever happened.
    """
    from app.chat import render

    try:
        for reply in render.addressed(reply_for(reply_id, wa_id), wa_id):
            await channel.send(reply)
    except SendError as exc:
        log.error("platform bot could not reply to %s: %s", wa_id, exc)
