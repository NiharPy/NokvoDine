"""A diner who sends something the bot cannot read gets an answer, not silence.

⚠️ THIS IS A REGRESSION SUITE FOR A REAL OUTAGE, 2026-09-19. One diner went
silent mid-order and stayed silent for days while every other diner on the same
number was served normally. The cause was `app/api/webhooks.py` dropping any
message `message_text` could not read — image, location, video, document,
sticker — with `continue` and no reply at all.

Silence is the one failure mode this product cannot afford, because it is
indistinguishable from a business ignoring somebody. It also cannot be
diagnosed: the gate report in `app/diagnose.py` shows every switch open, the
owner sees nothing, and the diner's own retries take the identical silent path
forever, since nothing about their state has changed.

THE RULE THESE PIN: a type that is not in `_NO_REPLY_TYPES` gets a sentence.
The default is to speak, so a message type Meta adds later fails towards
answering rather than back into the silence this suite exists to prevent.
"""

from __future__ import annotations

import pytest

from app.api import webhooks
from app.models.whatsapp import ChannelProvider
from app.chat import navigation
from tests.cart.conftest import DINER
from tests.channels.test_webhooks import envelope
from tests.cart.test_flow_dispatch import chat  # noqa: F401

pytestmark = pytest.mark.asyncio


async def deliver(kind: str, payload: dict | None = None, *, wamid="wamid.U1"):
    """One inbound message of `kind`, through the real handler."""
    body = envelope("flow-phone", "ignored", wamid)
    message = body["entry"][0]["changes"][0]["value"]["messages"][0]
    message.pop("text", None)
    message.update(type=kind, **{kind: payload} if payload is not None else {})
    message["from"] = DINER
    await webhooks.handle_inbound(body, ChannelProvider.gupshup)


def bodies(recorder):
    return [p.get("text", {}).get("body", "") for p in recorder.sent]


# ------------------------------------------------------------- the silence


@pytest.mark.parametrize(
    "kind, payload",
    [
        ("image", {"id": "media-1"}),
        ("location", {"latitude": 17.4126, "longitude": 78.4071}),
        ("video", {"id": "media-2"}),
        ("document", {"id": "media-3"}),
        ("sticker", {"id": "media-4"}),
        ("contacts", None),
    ],
)
async def test_an_unreadable_message_is_always_answered(chat, kind, payload):  # noqa: F811
    """⚠️ THE BUG ITSELF. Every one of these used to return None from
    `message_text` and hit a bare `continue` — no reply, no claim, no trace
    anywhere a person would look."""
    await deliver(kind, payload)

    assert chat.recorder.sent, f"{kind} got no reply at all"
    assert any("type" in b.lower() or "missed" in b.lower() for b in bodies(chat.recorder))


async def test_a_reaction_stays_silent(chat):  # noqa: F811
    """⚠️ AND THE EXCEPTION THAT PROVES THE RULE. A reaction is an emoji placed
    on a message we already answered — not a question. A bot that argues back
    when it is thumbs-upped is worse than one that says nothing."""
    await deliver("reaction", {"message_id": "wamid.A", "emoji": "👍"})

    assert chat.recorder.sent == []


async def test_a_system_message_stays_silent(chat):  # noqa: F811
    await deliver("system", {"body": "user changed their phone number"})

    assert chat.recorder.sent == []


# ------------------------------------------------------- the address stage


async def test_a_pin_sent_while_being_asked_for_an_address_is_named(
    chat, db, restaurant  # noqa: F811
):
    """⚠️ THE CASE THAT CAUSED THE OUTAGE, AND THE ONE THE DINER GOT RIGHT.

    Asked "where should we deliver this?", sharing a pin is a REASONABLE
    answer — arguably better than the typed one we asked for, since it carries
    real coordinates. Answering it with the generic "I can only read typed
    messages" would read as not having noticed what they did.
    """
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = "await_address"
    await db.commit()

    await deliver("location", {"latitude": 17.4126, "longitude": 78.4071})

    assert chat.recorder.sent
    assert "pin" in bodies(chat.recorder)[0].lower()


async def test_a_pin_sent_at_any_other_time_gets_the_general_answer(
    chat, db, restaurant  # noqa: F811
):
    """Not mid-address, so there is nothing clever to say about it."""
    session = await navigation._session(db, restaurant.id, DINER)
    session.stage = "new"
    await db.commit()

    await deliver("location", {"latitude": 17.4126, "longitude": 78.4071})

    assert chat.recorder.sent
    assert "pin" not in bodies(chat.recorder)[0].lower()


# ------------------------------------------------------------- the album


async def test_a_photo_album_is_answered_once(chat):  # noqa: F811
    """⚠️ ONE SENTENCE PER DINER PER ENVELOPE. WhatsApp delivers an album as
    several `image` messages inside ONE envelope. The idempotency guard cannot
    collapse them — they are genuinely different messages with different ids —
    so four apologies would go out for what the diner experienced as a single
    action.
    """
    body = envelope("flow-phone", "ignored", "wamid.ALBUM1")
    value = body["entry"][0]["changes"][0]["value"]
    value["messages"] = [
        {"id": f"wamid.ALBUM{n}", "from": DINER, "type": "image",
         "image": {"id": f"media-{n}"}}
        for n in range(1, 5)
    ]

    await webhooks.handle_inbound(body, ChannelProvider.gupshup)

    assert len(chat.recorder.sent) == 1, "one action, one apology"
