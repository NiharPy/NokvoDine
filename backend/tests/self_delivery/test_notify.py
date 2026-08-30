"""Handing the rider their link, from NOKVO's own number.

⚠️ ONE SENDER FOR EVERY RESTAURANT, WHICH IS THE OPPOSITE OF SIGN-IN.
`app/identity/sender.py` falls back to a restaurant's own number because an
owner whose WhatsApp connection is broken cannot receive a code sent through it.
A rider has no such circularity, so the argument that chain gave up on holds in
full here: one sender is one template, instead of a template needing approval on
every WABA the platform ever onboards.

⚠️ AN UNSET TEMPLATE SENDS NOTHING, AND DOES NOT BURN ATTEMPTS. A rider has
never messaged NOKVO, so the 24-hour window is shut before the first message
exists — free-form text would deliver for nobody while looking, from this side,
exactly like it worked. And an unconfigured deployment is a human's problem to
fix once, not a reason to abandon every run in the queue to a human separately.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.channels.base import SendError
from app.core.config import settings
from app.models.order import OrderStatus
from app.models.self_delivery import DeliveryRun, RunStatus
from app.orders.service import OrderService
from app.self_delivery import runs, tokens
from app.self_delivery.notify import RiderNotifier


class FakeChannel:
    """Records what was sent, and can be told to refuse."""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.sent: list[dict] = []
        self.error = error

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        if self.error is not None:
            raise self.error
        return "wamid.TEST"


@pytest.fixture(autouse=True)
def _template(monkeypatch):
    monkeypatch.setattr(settings, "self_delivery_template", "nokvo_delivery_run")
    monkeypatch.setattr(settings, "platform_phone_number_id", "1342343178954784")
    monkeypatch.setattr(settings, "platform_access_token", "token")


@pytest.fixture
async def offered(db, sessions, self_delivering, rider, make_order):
    """One run sitting at `offered`, waiting to be told."""
    order = await make_order()
    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.ready
    )
    run = (
        await db.execute(select(DeliveryRun).where(DeliveryRun.order_id == order.id))
    ).scalars().one()
    return order, run


async def _drain(sessions, channel):
    return await RiderNotifier(sessions, channel=channel).drain_once()


async def test_the_rider_is_sent_a_template_with_the_link_in_its_button(
    db, sessions, offered, self_delivering
):
    order, run = offered
    channel = FakeChannel()

    result = await _drain(sessions, channel)

    assert result == {"sent": 1, "failed": 0}
    (payload,) = channel.sent
    assert payload["to"] == run.partner_phone
    assert payload["type"] == "template"
    assert payload["template"]["name"] == "nokvo_delivery_run"
    body = payload["template"]["components"][0]["parameters"]
    assert [p["text"] for p in body][:2] == [self_delivering.name, order.code]


async def test_the_button_carries_the_token_alone_and_not_a_url(sessions, offered):
    """⚠️ META'S DYNAMIC URL BUTTON APPENDS A SUFFIX TO A REGISTERED BASE.

    Sending a whole URL is not an error at the API and is a dead link on a
    phone — the base appears twice. This is the kind of mistake that only shows
    up when somebody taps it.
    """
    channel = FakeChannel()

    await _drain(sessions, channel)

    button = channel.sent[0]["template"]["components"][1]
    assert button["sub_type"] == "url"
    suffix = button["parameters"][0]["text"]
    assert "http" not in suffix
    assert "/" not in suffix


async def test_the_link_in_the_message_is_the_one_that_opens_the_run(
    db, sessions, offered
):
    """The token is minted inside the send, so this is the only check that the
    thing on the rider's phone actually resolves."""
    _, run = offered
    channel = FakeChannel()

    await _drain(sessions, channel)

    token = channel.sent[0]["template"]["components"][1]["parameters"][0]["text"]
    await db.refresh(run)
    assert run.token_hash == tokens.fingerprint(token)
    assert (await runs.resolve(db, token)).id == run.id


async def test_a_queued_send_is_not_a_delivered_one(db, sessions, offered):
    """⚠️ `accepted_at` MEANS GRAPH RETURNED 200. THAT IS NOT DELIVERY.

    A WABA with no currency configured accepted every send and dropped all of
    them; the only reason anybody found out was that these were separate
    columns. `delivered_msg_at` is set by a status webhook and by nothing here.
    """
    _, run = offered

    await _drain(sessions, FakeChannel())

    await db.refresh(run)
    assert run.message_id == "wamid.TEST"
    assert run.accepted_at is not None
    assert run.delivered_msg_at is None


async def test_a_run_is_only_notified_once(sessions, offered):
    channel = FakeChannel()

    first = await _drain(sessions, channel)
    second = await _drain(sessions, channel)

    assert first["sent"] == 1
    assert second == {"sent": 0, "failed": 0}
    assert len(channel.sent) == 1


# ------------------------------------------------------- when it cannot send


async def test_an_unset_template_sends_nothing_and_burns_no_attempt(
    db, sessions, offered, monkeypatch
):
    """An unconfigured deployment is one human fix, not a reason to abandon
    every run in the queue separately."""
    _, run = offered
    monkeypatch.setattr(settings, "self_delivery_template", "")

    result = await RiderNotifier(sessions).drain_once()

    assert result == {"sent": 0, "failed": 1}
    await db.refresh(run)
    assert run.failed_at is None, "the run was abandoned over a config problem"
    assert run.message_id is None
    assert run.token_hash is None, "a link was minted for a message never sent"


async def test_a_permanent_refusal_stops_the_retries(db, sessions, offered):
    """Meta refusing identically forever — a number that cannot receive, a
    template that does not exist. Retrying spends a round trip to be told so
    again. The run stays `offered`: the order genuinely still needs carrying,
    and the console's "Send to rider" button is the human answer."""
    _, run = offered
    channel = FakeChannel(error=SendError("template not found", permanent=True))

    await _drain(sessions, channel)

    await db.refresh(run)
    assert run.failed_at is not None
    assert run.status is RunStatus.offered
    assert run.token_hash is None
    assert "template not found" in run.last_error


async def test_a_transient_refusal_is_retried_with_a_fresh_token(
    db, sessions, offered
):
    """The old token has been through a request that went wrong, and reusing it
    buys nothing."""
    _, run = offered

    await _drain(sessions, FakeChannel(error=SendError("502 upstream")))
    await db.refresh(run)
    assert run.failed_at is None
    assert run.token_hash is None

    channel = FakeChannel()
    assert (await _drain(sessions, channel))["sent"] == 1
    await db.refresh(run)
    assert run.token_hash is not None


async def test_an_abandoned_run_is_not_picked_up_again(db, sessions, offered):
    channel = FakeChannel(error=SendError("gone", permanent=True))
    await _drain(sessions, channel)

    again = await _drain(sessions, FakeChannel())

    assert again == {"sent": 0, "failed": 0}
