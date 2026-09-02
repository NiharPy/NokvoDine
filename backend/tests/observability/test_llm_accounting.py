"""What a model call cost, and what must never be recorded with it.

⚠️ THE PRECONDITION IS THE INTERESTING PART. A streaming completion returns NO
usage block unless `stream_options: {"include_usage": true}` is sent — so
accounting built without that dispatcher change records nulls forever while
looking like it works. `test_the_stream_asks_for_usage` is the test that would
catch somebody removing it.
"""

from __future__ import annotations

import json

import pytest

from app.chat import accounting
from app.chat.dispatcher import Attempt, _STREAM_OPTIONS, _sse_deltas
from app.models import LLMCall

pytestmark = pytest.mark.asyncio


class FakeResponse:
    """The lines an Azure/OpenAI SSE stream actually sends."""

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line


def _chunk(**body) -> str:
    return "data: " + json.dumps(body)


# --------------------------------------------------------- the precondition


def test_the_stream_asks_for_usage():
    """⚠️ WITHOUT THIS THERE IS NO TOKEN COUNT AT ALL, and nothing else here
    would fail — the columns would simply stay null forever."""
    assert _STREAM_OPTIONS == {"include_usage": True}


async def test_the_usage_chunk_is_not_walked_past():
    """⚠️ IT HAS NO `choices`, WHICH IS WHY IT IS EASY TO DROP. The final chunk
    carries an empty `choices` list and the whole call's `usage`; a parser that
    only looks inside `choices` — which this one did — misses it entirely."""
    usage: dict = {}
    response = FakeResponse(
        [
            _chunk(choices=[{"delta": {"role": "assistant"}}]),
            _chunk(choices=[{"delta": {"content": "Try "}}]),
            _chunk(choices=[{"delta": {"content": "the biryani."}}]),
            _chunk(choices=[], usage={"prompt_tokens": 412, "completion_tokens": 37}),
            "data: [DONE]",
        ]
    )

    text = "".join([piece async for piece in _sse_deltas(response, usage)])

    assert text == "Try the biryani."
    assert usage == {"prompt_tokens": 412, "completion_tokens": 37}


async def test_a_stream_without_usage_still_yields_its_text():
    """A provider that ignores `stream_options` must not break the reply."""
    usage: dict = {}
    response = FakeResponse(
        [_chunk(choices=[{"delta": {"content": "hello"}}]), "data: [DONE]"]
    )

    text = "".join([piece async for piece in _sse_deltas(response, usage)])

    assert text == "hello"
    assert usage == {}


# ------------------------------------------------------------- the recording


class Decision:
    intent = "dish_recommendation"
    source = "embedding"
    latency_ms = 41.2


def _attempt(model="nano", **kw) -> Attempt:
    return Attempt(
        model, f"{model}-deploy", kw.pop("status", 200),
        prompt_tokens=kw.pop("prompt_tokens", 412),
        completion_tokens=kw.pop("completion_tokens", 37),
        latency_ms=kw.pop("latency_ms", 2600.0),
        **kw,
    )


@pytest.fixture
def recording(monkeypatch, sqlite_file_db):
    """Point `accounting` at the test database.

    ⚠️ IT OPENS ITS OWN SESSION RATHER THAN TAKING ONE, and that is deliberate
    in the module rather than an oversight here: it runs as a streaming response
    drains, by which point FastAPI has already finalised the request's `yield`
    dependencies — reusing that session would be a use-after-close.
    """
    # `sqlite_file_db` yields (engine, sessionmaker); the module wants a
    # callable that opens a session.
    _engine, factory = sqlite_file_db
    monkeypatch.setattr(accounting, "SessionLocal", factory)
    return factory


async def test_a_call_is_recorded(recording):
    from sqlalchemy import select

    await accounting.record([_attempt()], Decision())

    async with recording() as db:
        row = (await db.execute(select(LLMCall))).scalar_one()
    assert row.model == "nano"
    assert row.prompt_tokens == 412
    assert row.completion_tokens == 37
    assert row.completion_latency_ms == 2600.0
    assert row.router_latency_ms == 41.2
    assert row.fell_back is False


async def test_the_row_holds_no_message_content():
    """⚠️ THE COLUMN LIST IS THE GUARANTEE. On `/dine` the words are a diner's
    food preferences and sometimes their address, and a table holding them
    would undo what §33 spends its effort on. There is also no `wa_id`: cost
    analysis works over (model, intent, day), and attributing spend to a named
    person is a different product with different consent."""
    columns = {c.name for c in LLMCall.__table__.columns}

    for forbidden in (
        "prompt", "messages", "content", "reply", "response", "text",
        "wa_id", "diner_wa_id", "session_id",
    ):
        assert forbidden not in columns, forbidden


async def test_a_fallback_is_recorded_as_one(recording):
    """⚠️ THE FALLBACK IS THE EVENT WORTH SEEING. A 429 pushing a turn onto a
    costlier model is a quota problem becoming a bill problem — which is
    normally noticed on the invoice."""
    from sqlalchemy import select

    await accounting.record(
        [_attempt("nano", status=429), _attempt("mini")], Decision()
    )

    async with recording() as db:
        row = (await db.execute(select(LLMCall))).scalar_one()
    assert row.fell_back is True
    assert row.model == "mini", "the model that ANSWERED, not the one routed to"


async def test_missing_usage_is_null_not_zero(recording):
    """⚠️ NULL MEANS "NOT REPORTED". Summing zeros for calls made before
    `stream_options` would understate a month's spend while looking complete."""
    from sqlalchemy import select

    await accounting.record(
        [_attempt(prompt_tokens=None, completion_tokens=None)], Decision()
    )

    async with recording() as db:
        row = (await db.execute(select(LLMCall))).scalar_one()
    assert row.prompt_tokens is None
    assert row.completion_tokens is None


async def test_a_database_failure_does_not_raise(monkeypatch):
    """⚠️ THE DINER ALREADY HAS THEIR ANSWER. A failure to record the call must
    not turn a successful reply into an error — `_issue_invoice`'s rule from
    §65, applied again."""
    def broken():
        raise RuntimeError("database gone")

    monkeypatch.setattr(accounting, "SessionLocal", broken)

    await accounting.record([_attempt()], Decision())  # must not raise


async def test_nothing_is_recorded_for_an_empty_attempt_list(recording):
    from sqlalchemy import select

    await accounting.record([], Decision())

    async with recording() as db:
        assert (await db.execute(select(LLMCall))).scalars().all() == []
