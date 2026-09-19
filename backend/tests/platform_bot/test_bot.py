"""The bot on NOKVO's own number.

Every assertion here is about a message a stranger receives from an unknown +1
number, so the shape matters as much as the content: WhatsApp truncates
interactive messages past its limits SILENTLY, with nothing on the diner's
phone to say a button lost its last word.
"""

from __future__ import annotations

import pytest

from app.platform_bot import copy, handler
from app.platform_bot.links import (
    mint_history_token,
    read_history_token,
)

WA_ID = "919000000001"


def _greeting() -> dict:
    return handler.greeting()


def _buttons(message: dict) -> list[dict]:
    return [b["reply"] for b in message["interactive"]["action"]["buttons"]]


# ------------------------------------------------------------------ greeting


def test_the_greeting_and_the_question_are_one_message():
    """⚠️ ONE NOTIFICATION FOR ONE THOUGHT.

    A greeting followed by a separate "what would you like?" arrives as two
    buzzes, and the second lands while the first is still being read. The
    question is the body of the message that carries the buttons.
    """
    replies = handler.reply_for(None, WA_ID)

    assert len(replies) == 1
    assert replies[0]["interactive"]["type"] == "button"
    body = replies[0]["interactive"]["body"]["text"]
    assert "NOKVO Dine" in body
    assert body.rstrip().endswith("?"), "the greeting has to ask something"


def test_there_are_exactly_three_buttons_and_they_fit():
    """⚠️ META TRUNCATES SILENTLY. A button title over 20 characters loses its
    tail with no error anywhere, and reads to a diner as a typo.

    THREE IS NOW THE CEILING, NOT A BUDGET WITH ROOM IN IT. This asserted two
    while the greeting held a spare slot; the recommender spent it on "Near
    me". A fourth button is not a thing that can be added — it is a thing that
    has to replace one of these — and this test is where that is discovered.
    """
    buttons = _buttons(_greeting())

    assert len(buttons) == 3
    assert [b["id"] for b in buttons] == [
        handler.NEARBY, handler.DISCOVER, handler.ORDERS
    ]
    for button in buttons:
        assert 0 < len(button["title"]) <= 20, button
    assert len(_greeting()["interactive"]["header"]["text"]) <= 60


def test_the_button_ids_cannot_collide_with_a_restaurants():
    """The cart and menu ids in `app/chat/render.py` travel on a restaurant's
    number and these on NOKVO's. One shared prefix would make that separation
    an accident rather than a rule."""
    from app.chat import render

    assert handler.DISCOVER.startswith("nokvo:")
    assert handler.ORDERS.startswith("nokvo:")
    assert handler.NEARBY.startswith("nokvo:")
    assert not render.is_cart_action(handler.DISCOVER)
    assert not render.is_menu_action(handler.ORDERS)

    # ⚠️ AND THE MINTED ONES TOO. `recommend.encode` builds an id per message
    # rather than using a constant, so the prefix rule has to be asserted
    # against something it actually produces — a constant here would pass
    # while the ids on the wire drifted.
    from app.platform_bot import recommend

    minted = recommend.encode(12.9716, 77.6169, "biryani")
    assert minted.startswith("nokvo:")
    assert not render.is_cart_action(minted)
    assert not render.is_menu_action(minted)


# ------------------------------------------------------------------- the two


def test_discover_hands_over_the_dine_link(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "https://dine.example")

    body = handler.reply_for(handler.DISCOVER, WA_ID)[0]["text"]["body"]

    assert "https://dine.example/dine" in body
    # Nothing personal in it: this link is shareable and carries no token.
    assert WA_ID not in body


def test_my_orders_hands_over_a_link_bound_to_this_diner(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "https://dine.example")

    body = handler.reply_for(handler.ORDERS, WA_ID)[0]["text"]["body"]
    token = body.split("/h/")[1].split()[0]

    assert read_history_token(token) == WA_ID
    # ⚠️ THE PHONE NUMBER ITSELF IS NEVER IN THE URL. It is inside a signature,
    # so a link in somebody's chat history is not also a phone number in a
    # server log or a browser's address bar.
    assert WA_ID not in body.split("_This link")[0].replace(token, "")


def test_the_expiry_is_stated_where_the_link_is_given():
    """Being told beforehand is the difference between "tap the button again"
    and "the link is broken"."""
    body = handler.reply_for(handler.ORDERS, WA_ID)[0]["text"]["body"]

    assert "hour" in body
    assert copy.ORDERS_BUTTON in body


def test_anything_unrecognised_greets_rather_than_apologises(monkeypatch):
    """A bot that says "I didn't understand" while holding two buttons is just
    being difficult. The greeting IS the fallback."""
    for unknown in (None, "", "hi", "menu", "cart:checkout", "nokvo:nonsense"):
        replies = handler.reply_for(unknown, WA_ID)
        assert replies[0]["interactive"]["type"] == "button", unknown


# ------------------------------------------------------------------ the token


def test_a_history_token_is_single_purpose():
    """⚠️ THE `aud` CLAIM IS WHAT KEEPS TWO CREDENTIALS APART.

    A console session cookie is signed with the SAME key. Without an audience
    check, one could be pasted in where the other is expected — and a session
    token names a user id, which would then be read as a phone number.
    """
    from app.core.security import create_session_token

    assert read_history_token(create_session_token(7)) is None


def test_a_tampered_token_opens_nothing():
    token = mint_history_token(WA_ID)

    assert read_history_token(token[:-4] + "AAAA") is None
    assert read_history_token("not-a-token") is None
    assert read_history_token("") is None


def test_a_token_expires(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.core.config import settings

    monkeypatch.setattr(settings, "platform_history_ttl_minutes", 60)
    stale = datetime.now(UTC) - timedelta(minutes=61)

    assert read_history_token(mint_history_token(WA_ID, now=stale)) is None
    assert read_history_token(mint_history_token(WA_ID)) == WA_ID


@pytest.mark.asyncio
async def test_a_send_failure_does_not_escape():
    """The webhook's contract with Meta is a fast 200 whatever happened."""
    from app.channels.base import SendError

    class Broken:
        async def send(self, payload):
            raise SendError("nope")

    await handler.handle(Broken(), WA_ID, {})  # must not raise

    # ⚠️ AND A MESSAGE THAT IS NOT A MESSAGE AT ALL. `handle` takes the raw
    # dict off the webhook now rather than a parsed reply id, so "malformed"
    # includes shapes that have no `.get` — the contract is a fast 200
    # whatever happened, and None is the cheapest proof of it.
    await handler.handle(Broken(), WA_ID, None)  # must not raise
