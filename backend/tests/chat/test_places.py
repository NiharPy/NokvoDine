"""`POST /api/chat` — the cards, and the promise that they are real.

The stream is consumed as events rather than as a string. What matters here is
not the prose (a live model writes that) but the CONTRACT around it: which
events appear, in which order, and what happens to the reply when discovery
falls over.

The dispatcher is faked throughout. These tests are about grounding and
streaming, and a real Azure call would make them a network test.
"""

from __future__ import annotations

import json
from datetime import time

import pytest

from app.chat import api as chat_api
from app.chat.api import ChatMessage, ChatRequest, _kitchens_block, _stream
from app.discovery.query import parse
from app.router.schemas import RoutingDecision
from tests.discovery.conftest import add_item, add_restaurant


class _FakeRouter:
    async def route(self, message: str) -> RoutingDecision:
        return RoutingDecision(
            intent="dish_recommendation",
            model="nano",
            confidence=0.9,
            complexity="normal",
            source="fastpath",
            language="en",
            latency_ms=12.0,
        )


class _FakeDispatcher:
    """Records the conversation it was handed, and streams a fixed reply."""

    seen: list[dict] = []
    reply = "Deccan Dum House is the one to beat tonight."

    async def stream(self, decision, conversation):
        type(self).seen = conversation
        yield "delta", type(self).reply
        yield "done", []


@pytest.fixture
def dispatcher(monkeypatch):
    monkeypatch.setattr(chat_api, "Dispatcher", _FakeDispatcher)
    return _FakeDispatcher


async def _events(db, message: str, **kwargs) -> list[dict]:
    body = ChatRequest(messages=[ChatMessage(role="user", content=message)], **kwargs)
    out = []
    async for chunk in _stream(body, _FakeRouter(), db):
        payload = chunk.removeprefix("data: ").strip()
        if payload != "[DONE]":
            out.append(json.loads(payload))
    return out


def _of(events: list[dict], kind: str) -> list[dict]:
    return [e for e in events if e["type"] == kind]


async def _kitchen(db):
    deccan = await add_restaurant(
        db,
        "deccan-dum-house",
        "Deccan Dum House",
        cuisine="Hyderabadi",
        area="Within 6 km of Tolichowki, Hyderabad",
        latitude=17.3985,
        longitude=78.4012,
        whatsapp_phone="919000000101",
        is_demo=True,
        opens_at=time(11, 30),
        closes_at=time(23, 30),
    )
    await add_item(
        db,
        deccan,
        "Chicken Dum Biryani",
        price_paise=34000,
        veg=False,
        spice="hot",
        popular=True,
    )
    await add_item(
        db, deccan, "Veg Dum Biryani", slug="v", price_paise=26000, spice="medium"
    )
    return deccan


@pytest.mark.asyncio
async def test_cards_are_emitted_before_the_first_token(db, dispatcher):
    """A diner should be reading kitchens while the prose is still being written.

    Retrieval takes tens of milliseconds and the answer takes seconds, so
    holding the cards back until the end would waste the whole gap.
    """
    await _kitchen(db)

    events = await _events(db, "best biryani near me")
    order = [e["type"] for e in events]

    assert order.index("data-places") < order.index("text-start")
    assert order.index("data-routing") < order.index("data-places")


@pytest.mark.asyncio
async def test_the_cards_carry_real_rows_and_the_kitchens_own_whatsapp(db, dispatcher):
    await _kitchen(db)

    (event,) = _of(await _events(db, "best biryani near me"), "data-places")
    place = event["data"]["places"][0]

    assert place["name"] == "Deccan Dum House"
    assert place["whatsapp_phone"] == "919000000101"
    assert place["is_demo"] is True
    assert [d["name"] for d in place["dishes"]] == [
        "Chicken Dum Biryani",
        "Veg Dum Biryani",
    ]


@pytest.mark.asyncio
async def test_nothing_found_emits_no_part_at_all(db, dispatcher):
    """Absence is the signal, as it is for `data-options`.

    An empty list would have the client render a header counting zero
    kitchens, which is a worse answer than saying nothing.
    """
    await _kitchen(db)

    assert _of(await _events(db, "prawn biryani"), "data-places") == []
    assert _of(await _events(db, "hello"), "data-places") == []


@pytest.mark.asyncio
async def test_the_resolved_query_rides_along_so_the_client_can_re_run_it(
    db, dispatcher
):
    """"Show distances" must return the SAME kitchens, plus distances.

    It can only do that by re-running the search the server actually ran, which
    means the server has to say what that was.
    """
    await _kitchen(db)

    (event,) = _of(await _events(db, "spicy veg biryani under 400"), "data-places")

    assert event["data"]["query"] == "biryani"
    assert event["data"]["filters"] == {
        "veg": True,
        "max_price_paise": 40000,
        "spice": "hot",
    }
    assert event["data"]["located"] is False


@pytest.mark.asyncio
async def test_coordinates_reach_the_distance_calculation(db, dispatcher):
    await _kitchen(db)

    (event,) = _of(
        await _events(db, "biryani", lat=17.3985, lng=78.4012), "data-places"
    )

    assert event["data"]["places"][0]["distance_km"] == 0.0
    assert event["data"]["located"] is True


@pytest.mark.asyncio
async def test_the_model_is_shown_the_rows_it_is_allowed_to_name(db, dispatcher):
    """The grounding block, and where it sits.

    Immediately before the latest turn — the last thing read before the answer
    is written, matching where the language hint goes and for the same reason.
    """
    await _kitchen(db)
    await _events(db, "best biryani near me")

    blocks = [
        m["content"] for m in dispatcher.seen if m["content"].startswith("KITCHENS FOUND")
    ]
    assert len(blocks) == 1
    assert "Deccan Dum House" in blocks[0]
    assert "₹340" in blocks[0]

    roles = [m["role"] for m in dispatcher.seen]
    assert roles[-1] == "user", "the diner's turn stays last"


@pytest.mark.asyncio
async def test_no_grounding_block_when_nothing_was_found(db, dispatcher):
    """The prompt covers the empty case in prose; an empty block is just tokens."""
    await _kitchen(db)
    await _events(db, "prawn biryani")

    assert not [
        m for m in dispatcher.seen if m["content"].startswith("KITCHENS FOUND")
    ]


@pytest.mark.asyncio
async def test_a_discovery_failure_costs_the_cards_and_not_the_answer(
    db, dispatcher, monkeypatch
):
    """The breadth of that `except` is the point.

    The cards are an enhancement; the reply is the product. A diner whose
    database is having a bad minute should still get an answer.
    """

    async def explode(*args, **kwargs):
        raise RuntimeError("the database is having a bad minute")

    monkeypatch.setattr(chat_api, "find_places", explode)

    events = await _events(db, "best biryani near me")

    assert _of(events, "data-places") == []
    assert _of(events, "error") == []
    assert "".join(e["delta"] for e in _of(events, "text-delta")) == dispatcher.reply
    assert events[-1]["type"] == "finish"


@pytest.mark.asyncio
async def test_an_address_request_is_stripped_and_never_rendered(db, dispatcher):
    """README §33's open item, closed at the source.

    The prompt tells the model never to ask for an address. If it does anyway,
    the sentinel is removed from the visible text and NO form is offered — a
    form collecting a home address on a surface that takes no orders is the
    harm, not the phrasing of the question.
    """
    dispatcher.reply = "Where should this go?\n[[ADDRESS]]"
    try:
        events = await _events(db, "biryani")
    finally:
        dispatcher.reply = "Deccan Dum House is the one to beat tonight."

    assert _of(events, "data-address-request") == []
    visible = "".join(e["delta"] for e in _of(events, "text-delta"))
    assert "[[ADDRESS]]" not in visible
    assert visible == "Where should this go?"


@pytest.mark.asyncio
async def test_reply_options_still_work_alongside_cards(db, dispatcher):
    """The two parts are independent; adding one must not have removed the other."""
    await _kitchen(db)
    dispatcher.reply = "Which one?\n[[OPTIONS]] Chicken | Mutton"
    try:
        events = await _events(db, "biryani")
    finally:
        dispatcher.reply = "Deccan Dum House is the one to beat tonight."

    (options,) = _of(events, "data-options")
    assert options["data"]["options"] == ["Chicken", "Mutton"]
    assert _of(events, "data-places")


# ------------------------------------------------------------- the facts block


@pytest.mark.asyncio
async def test_the_facts_block_states_what_the_model_must_not_guess(db):
    """Closed and distance are facts a model would otherwise invent.

    The prompt forbids inventing an opening time; that only means anything if
    the true one is in front of it.
    """
    from app.api.discovery import find_places

    kitchen = await add_restaurant(
        db,
        "shut",
        "Shut Kitchen",
        cuisine="Andhra",
        area="Within 6 km of Ameerpet, Hyderabad",
        opens_at=time(23, 0),
        closes_at=time(23, 30),
        accepts_orders=False,
    )
    await add_item(db, kitchen, "Biryani", price_paise=30000, spice="hot")

    block = _kitchens_block(await find_places(db, parse("biryani")))

    assert block.startswith("KITCHENS FOUND")
    assert "Andhra · Ameerpet" in block
    assert "not taking orders right now" in block
    assert "₹300" in block
    assert "[non-veg, spice: hot]" in block or "[veg, spice: hot]" in block


@pytest.mark.asyncio
async def test_the_facts_block_admits_what_it_is_not_showing(db):
    """The model must not tell a diner the menu is three dishes long.

    Worded as "matched" rather than "on their menu" because that is what
    `dish_count` counts — a kitchen's actual menu is nearly always larger, and
    the card's expand control fetches that instead.
    """
    from app.api.discovery import find_places

    kitchen = await add_restaurant(db, "many", "Many Biryanis")
    for i in range(8):
        await add_item(db, kitchen, f"Biryani {i}", slug=f"b{i}", price_paise=10000 + i)

    block = _kitchens_block(await find_places(db, parse("biryani")))

    assert "(+5 more matched, not listed)" in block
