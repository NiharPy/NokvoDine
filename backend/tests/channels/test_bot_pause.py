"""The owner takes the conversation back — the automatic pause and the console
switch, in `app/messaging/gate.py` and `app/api/webhooks.py:handle_inbound`.

Both stop a reply from being composed at all, above every branch in
`handle_inbound` — no LLM call, no cart mutation, no send. What must still
happen underneath the silence is claiming the delivery (so Meta does not
redeliver forever and the 24h customer-service window `Notifier` reads from
`processed_messages` does not go stale), and ledgering every id the platform
itself sends (so an echo of our own reply can never be mistaken for the owner
and pause the bot on itself).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.api import webhooks
from app.channels import routing
from app.messaging import gate
from app.messaging.notifier import Notifier
from app.models.messaging import DinerSession, MessageStatus, ProcessedMessage
from app.models.notification import (
    Notification,
    NotificationKind,
    NotificationStatus,
)
from app.models.whatsapp import ChannelProvider

DINER_A = "919000000001"
DINER_B = "919000000009"


def message_envelope(
    phone_number_id: str,
    *,
    diner: str = DINER_A,
    text: str = "are you open?",
    wamid: str = "wamid.D1",
) -> dict:
    return {
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            "contacts": [{"profile": {"name": "Diner"}, "wa_id": diner}],
                            "messages": [
                                {
                                    "id": wamid,
                                    "from": diner,
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ]
    }


def catalog_order_envelope(
    phone_number_id: str, *, diner: str = DINER_A, wamid: str = "wamid.ORDER1"
) -> dict:
    """A catalog order — the FIRST branch `handle_inbound` checks, ahead of
    everything else, which makes it the sharpest proof that a pause preempts
    every branch and not just the free-text one."""
    return {
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            "contacts": [{"profile": {"name": "Diner"}, "wa_id": diner}],
                            "messages": [
                                {
                                    "id": wamid,
                                    "from": diner,
                                    "type": "order",
                                    "order": {
                                        "catalog_id": "cat-1",
                                        "product_items": [],
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        ]
    }


def echo_envelope(
    phone_number_id: str,
    *,
    to: str,
    echo_id: str = "wamid.OWNER1",
    field: str = "smb_message_echoes",
    key: str | None = None,
) -> dict:
    """An echo envelope in the shape Meta actually sends.

    ⚠️ THE ARRAY IS AT `value["message_echoes"]` EVEN WHEN THE FIELD IS
    `smb_message_echoes`, and this fixture used to get that wrong — it wrote the
    array under `field`, so the payload agreed with the parser instead of with
    Meta and the whole suite passed against a shape that never arrives. Meta's
    `smb_message_echoes` reference shows the mismatch in its syntax block and
    again in its worked example.

    `key` overrides it only so the fallback branch can be exercised.
    """
    return {
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": field,
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            (key or "message_echoes"): [
                                {
                                    "id": echo_id,
                                    "from": phone_number_id,
                                    "to": to,
                                    "type": "text",
                                    "text": {"body": "on my way, five minutes"},
                                }
                            ],
                        },
                    }
                ],
            }
        ]
    }


async def _returns(value):
    return value


def _no_reply_pipeline(calls: list[str]):
    async def _pipeline(body, session, engine):
        calls.append(body.message)

        class _Out:
            duplicate = False
            reply = "should never be sent"

        return _Out()

    return _pipeline


async def _record_inbound(db, *, wa_id: str, hours_ago: float) -> None:
    """What opens Meta's 24h customer-service window for `wa_id`."""
    db.add(
        ProcessedMessage(
            provider_message_id=f"wamid.IN{hours_ago}{wa_id}",
            diner_wa_id=wa_id,
            status=MessageStatus.processed,
            received_at=datetime.now(UTC) - timedelta(hours=hours_ago),
        )
    )
    await db.commit()


async def _queue_notification(db, restaurant, *, wa_id: str, code: str) -> Notification:
    row = Notification(
        event_key=Notification.key_for(code, NotificationKind.order_out_for_delivery),
        diner_wa_id=wa_id,
        restaurant_id=restaurant.id,
        order_code=code,
        kind=NotificationKind.order_out_for_delivery,
        body="Your order is out for delivery.",
    )
    db.add(row)
    await db.commit()
    return row


# ------------------------------------------------------------- the auto-pause


async def test_an_owner_reply_silences_the_bot_in_that_conversation(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )
    calls: list[str] = []
    monkeypatch.setattr(webhooks, "handle_message", _no_reply_pipeline(calls))

    await webhooks.handle_echoes(echo_envelope("pnid-live", to=DINER_A))
    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.D1"),
        ChannelProvider.gupshup,
    )

    assert calls == [], "the pipeline ran — an LLM call was spent on a paused conversation"
    assert fake_channel.sent == []


async def test_another_diners_conversation_keeps_its_bot(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )

    async def _pipeline(body, session, engine):
        class _Out:
            duplicate = False
            reply = "Two biryanis, coming up."

        return _Out()

    monkeypatch.setattr(webhooks, "handle_message", _pipeline)

    # The owner answers diner A by hand.
    await webhooks.handle_echoes(echo_envelope("pnid-live", to=DINER_A))

    # Diner B, an unrelated conversation, messages independently.
    await webhooks.handle_inbound(
        message_envelope(
            "pnid-live", diner=DINER_B, text="menu please", wamid="wamid.D2"
        ),
        ChannelProvider.gupshup,
    )

    assert fake_channel.texts() == ["Two biryanis, coming up."]
    assert fake_channel.recipients() == [DINER_B]


async def test_the_bot_speaks_again_once_the_window_elapses(db, restaurant):
    await gate.pause(db, restaurant.id, DINER_A)
    await db.commit()
    assert await gate.paused(db, restaurant.id, DINER_A) is True

    # Simulate the window having elapsed, rather than sleeping in a test.
    session = (
        await db.execute(
            select(DinerSession).where(
                DinerSession.restaurant_id == restaurant.id,
                DinerSession.diner_wa_id == DINER_A,
            )
        )
    ).scalar_one()
    session.bot_paused_until = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()

    assert await gate.paused(db, restaurant.id, DINER_A) is False


async def test_the_window_is_two_minutes(db, restaurant):
    """⚠️ THE NUMBER, ASSERTED, BECAUSE IT WAS MEASURED RATHER THAN CHOSEN.

    README §180 cut it from ten minutes: Diagnose → gated found the pause firing
    22 times in six hours on one Coexistence number, where at ten minutes and
    sliding a handful of hand-typed replies silences the bot for a morning.
    """
    assert gate.PAUSE == timedelta(minutes=2)

    before = datetime.now(UTC)
    await gate.pause(db, restaurant.id, DINER_A)
    await db.commit()

    until = (
        await db.execute(
            select(DinerSession.bot_paused_until).where(
                DinerSession.restaurant_id == restaurant.id,
                DinerSession.diner_wa_id == DINER_A,
            )
        )
    ).scalar_one()
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)

    assert timedelta(minutes=2) <= until - before <= timedelta(minutes=2, seconds=5)


async def test_each_owner_message_restarts_the_window_from_itself(db, restaurant):
    """⚠️ TWO MINUTES FROM THE LAST MESSAGE, NOT TWO MINUTES FROM THE FIRST AND
    NOT FOUR FROM TWO.

    The window slides, and both halves of that matter. A second owner message
    must push the end OUT — otherwise a conversation the owner is still running
    reopens under them mid-sentence — and it must push it out to
    `PAUSE` from THAT message rather than adding another `PAUSE` to whatever
    was already there, which would make a busy owner's chat silent for hours.
    """
    # An owner message a while back, most of whose window has already run down.
    await gate.pause(db, restaurant.id, DINER_A)
    # Committed before the read: the fixture sessionmaker sets `autoflush=False`,
    # so the row `pause` added is not visible to a SELECT until it is flushed.
    await db.commit()
    session = (
        await db.execute(
            select(DinerSession).where(
                DinerSession.restaurant_id == restaurant.id,
                DinerSession.diner_wa_id == DINER_A,
            )
        )
    ).scalar_one()
    session.bot_paused_until = datetime.now(UTC) + timedelta(seconds=10)
    await db.commit()

    # The next one they type.
    sent_at = datetime.now(UTC)
    await gate.pause(db, restaurant.id, DINER_A)
    await db.commit()
    await db.refresh(session)

    until = session.bot_paused_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)

    # Pushed out from the NEW message...
    assert until - sent_at >= timedelta(minutes=2)
    # ...and not stacked on top of the old one.
    assert until - sent_at <= timedelta(minutes=2, seconds=5)


async def test_an_echo_of_our_own_message_does_not_pause_anything(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """The trap: without the sent-message ledger, the bot would silence
    itself after every single reply it sends."""
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )

    async def _pipeline(body, session, engine):
        class _Out:
            duplicate = False
            reply = "On its way!"

        return _Out()

    monkeypatch.setattr(webhooks, "handle_message", _pipeline)

    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.D1"),
        ChannelProvider.gupshup,
    )
    assert fake_channel.sent, "sanity: the bot actually replied"
    sent_id = fake_channel.sent[-1] and "wamid.fake1"  # FakeChannel's first id

    # Meta echoes that exact id back — a Cloud API business sending through
    # another surface, or a quirk of the provider. Either way, it is US.
    await webhooks.handle_echoes(
        echo_envelope("pnid-live", to=DINER_A, echo_id=sent_id)
    )

    assert await gate.paused(db, restaurant.id, DINER_A) is False


async def test_a_paused_message_is_still_claimed(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """Not just ignored — `Notifier._within_window` reads this table as
    WhatsApp's 24h customer-service window, and would go stale otherwise."""
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )

    await webhooks.handle_echoes(echo_envelope("pnid-live", to=DINER_A))
    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.D9"),
        ChannelProvider.gupshup,
    )

    row = (
        await db.execute(
            select(ProcessedMessage).where(
                ProcessedMessage.provider_message_id == "wamid.D9"
            )
        )
    ).scalar_one()
    assert row.status is MessageStatus.ignored
    assert row.diner_wa_id == DINER_A
    assert row.received_at is not None


async def test_a_tap_is_ignored_while_paused(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """A catalog order — claimed before anything else in `handle_inbound`,
    including the router — must not slip in ahead of the pause check either."""
    await make_account(restaurant, phone_number_id="pnid-live")
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )

    called: list[dict] = []

    async def _catalog_order(db, channel, restaurant, diner_wa_id, message):
        called.append(message)

    monkeypatch.setattr(webhooks, "_catalog_order", _catalog_order)

    await webhooks.handle_echoes(echo_envelope("pnid-live", to=DINER_A))
    await webhooks.handle_inbound(
        catalog_order_envelope("pnid-live", diner=DINER_A),
        ChannelProvider.gupshup,
    )

    assert called == []
    assert fake_channel.sent == []


async def test_a_held_notification_is_not_dropped(db, sessions, restaurant):
    """Held, not skipped — unlike `skipped_window`/`skipped_opted_out`, a
    paused notification stays `pending` and goes out once the pause lifts."""
    await _record_inbound(db, wa_id=DINER_A, hours_ago=1)
    row = await _queue_notification(db, restaurant, wa_id=DINER_A, code="ND900001")

    await gate.pause(db, restaurant.id, DINER_A)
    await db.commit()

    handled = await Notifier(sessions, fake_channel_factory()).drain_once()

    assert handled == 0
    db.expire_all()
    await db.refresh(row)
    assert row.status is NotificationStatus.pending
    assert row.attempts == 0


def fake_channel_factory():
    from app.channels.base import Channel

    class _Recorder(Channel):
        name = "fake"

        def __init__(self) -> None:
            self.sent: list[dict] = []

        @property
        def configured(self) -> bool:
            return True

        async def send(self, payload: dict) -> str:
            self.sent.append(payload)
            return f"wamid.fake{len(self.sent)}"

        async def mark_read(self, message_id: str) -> None:
            return None

    return _Recorder()


# ---------------------------------------------------------- the console switch


async def test_the_console_switch_silences_every_conversation(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    account = await make_account(restaurant, phone_number_id="pnid-live")
    account.bot_enabled = False
    await db.commit()

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )
    calls: list[str] = []
    monkeypatch.setattr(webhooks, "handle_message", _no_reply_pipeline(calls))

    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.SW1"),
        ChannelProvider.gupshup,
    )

    assert calls == []
    assert fake_channel.sent == []


async def test_order_notifications_still_go_out_while_the_switch_is_off(
    db, sessions, restaurant, make_account
):
    """The switch stops the BOT talking. An order already placed is still
    owed its delivery updates."""
    from app.models.whatsapp import WhatsAppAccount

    await make_account(restaurant, phone_number_id="pnid-live", credentials=False)
    account = (
        await db.execute(
            select(WhatsAppAccount).where(WhatsAppAccount.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    account.bot_enabled = False
    await db.commit()

    await _record_inbound(db, wa_id=DINER_A, hours_ago=1)
    notification = await _queue_notification(
        db, restaurant, wa_id=DINER_A, code="ND900002"
    )

    sender = fake_channel_factory()
    handled = await Notifier(sessions, sender).drain_once()

    assert handled == 1
    db.expire_all()
    await db.refresh(notification)
    assert notification.status is NotificationStatus.sent
    assert sender.sent


# ------------------------------------------------------- the envelope's shape
#
# ⚠️ THESE PIN META'S SHAPE, NOT OURS, and they exist because the suite once
# agreed with the parser instead of with Meta. `echo_envelope` wrote the echo
# array under the change's `field`, `iter_echoes` read `value[field]`, every
# test passed, and the Coexistence path — the whole point of the feature —
# silently yielded nothing in production. See README §81.


def test_the_array_is_message_echoes_even_when_the_field_is_smb():
    """Meta's `smb_message_echoes` reference: `field` is `smb_message_echoes`,
    the array is at `value["message_echoes"]`. Shown in its syntax block and
    again in its worked example."""
    envelope = echo_envelope("pnid-live", to=DINER_A)
    change = envelope["entry"][0]["changes"][0]

    assert change["field"] == "smb_message_echoes"
    assert "message_echoes" in change["value"]
    assert "smb_message_echoes" not in change["value"]

    assert [echo["id"] for _, echo in routing.iter_echoes(envelope)] == [
        "wamid.OWNER1"
    ]


def test_the_cloud_api_field_reads_the_same_key():
    """`message_echoes` names the field AND the array there, so one key serves
    both paths."""
    envelope = echo_envelope("pnid-live", to=DINER_A, field="message_echoes")
    assert [echo["id"] for _, echo in routing.iter_echoes(envelope)] == [
        "wamid.OWNER1"
    ]


def test_an_array_keyed_by_its_own_field_is_still_read():
    """The belt-and-braces branch. Dropping an echo means the bot talks over an
    owner mid-conversation, so tolerating both shapes is the cheap side."""
    envelope = echo_envelope(
        "pnid-live", to=DINER_A, key="smb_message_echoes"
    )
    assert [echo["id"] for _, echo in routing.iter_echoes(envelope)] == [
        "wamid.OWNER1"
    ]


def test_a_non_echo_field_yields_nothing():
    """`messages` shares the envelope shape and must never reach this walker —
    an echo in the diner pipeline is the bot answering its own owner."""
    envelope = echo_envelope("pnid-live", to=DINER_A, field="messages")
    assert list(routing.iter_echoes(envelope)) == []


# ------------------------------------------------- the silence is now counted


async def test_a_switched_off_bot_counts_every_diner_it_ignores(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """⚠️ THE GATE WAS CORRECT AND COMPLETELY INVISIBLE, TWICE.

    §150 lost 54 messages over three days and §152 another 73 in twenty-four
    hours, both to this exact branch, and both were found by a person asking
    why a customer had been ignored — never by a machine. Staying quiet is the
    right behaviour; emitting nothing while doing it is what made it cost days.

    `BotSilentToDiners` in `deploy/prometheus/alerts.yml` reads this counter.
    """
    from app.core.observability import REGISTRY
    from app.models.whatsapp import WhatsAppAccount

    account = await make_account(restaurant, phone_number_id="pnid-live")
    account.bot_enabled = False
    await db.commit()

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )
    monkeypatch.setattr(webhooks, "handle_message", _no_reply_pipeline([]))

    def counted(reason: str) -> float:
        return (
            REGISTRY.get_sample_value("nokvo_messages_gated_total", {"reason": reason})
            or 0.0
        )

    before = counted("bot_disabled")
    # ⚠️ A DELTA, NOT AN ABSOLUTE. `REGISTRY` is process-wide and every other
    # test in this file that exercises the pause has already moved that label.
    paused_before = counted("conversation_paused")

    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.GATE1"),
        ChannelProvider.gupshup,
    )

    assert fake_channel.sent == [], "the switch must still silence the reply"
    assert counted("bot_disabled") == before + 1

    # ⚠️ AND IT IS LABELLED `bot_disabled`, NOT LUMPED IN WITH THE PAUSE.
    # Restaurant-wide "somebody must flip a switch back" and per-diner "the
    # owner is typing right now, this clears itself shortly" are
    # different incidents; a counter that conflated them would answer neither.
    #
    # It also proves the short-circuit survived: with the switch off,
    # `gate.paused` is never consulted, so its label cannot move.
    assert counted("conversation_paused") == paused_before


async def test_a_paused_conversation_is_counted_under_its_own_reason(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """The per-diner gate, which is what silences ONE diner while every other
    conversation on the same number is served normally."""
    from app.core.observability import REGISTRY
    from app.models.whatsapp import WhatsAppAccount

    await make_account(restaurant, phone_number_id="pnid-live")
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER_A,
            bot_paused_until=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    await db.commit()

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )
    monkeypatch.setattr(webhooks, "handle_message", _no_reply_pipeline([]))

    def counted(reason: str) -> float:
        return (
            REGISTRY.get_sample_value("nokvo_messages_gated_total", {"reason": reason})
            or 0.0
        )

    before = counted("conversation_paused")
    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_A, wamid="wamid.GATE2"),
        ChannelProvider.gupshup,
    )

    assert fake_channel.sent == []
    assert counted("conversation_paused") == before + 1


async def test_an_answered_diner_is_not_counted_as_gated(
    monkeypatch, sessions, db, restaurant, make_account, fake_channel
):
    """⚠️ THE GUARD ON THE ALERT. A counter that also ticked on the happy path
    would put `BotSilentToDiners` permanently above zero and make it useless —
    the same way a gauge that can rise and never fall trains people to ignore
    it."""
    from app.core.observability import REGISTRY

    await make_account(restaurant, phone_number_id="pnid-live")

    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(
        webhooks.registry, "provider_for", lambda s, r: _returns(fake_channel)
    )
    monkeypatch.setattr(webhooks, "handle_message", _no_reply_pipeline([]))

    def total() -> float:
        return sum(
            REGISTRY.get_sample_value("nokvo_messages_gated_total", {"reason": r}) or 0.0
            for r in ("bot_disabled", "conversation_paused")
        )

    before = total()
    await webhooks.handle_inbound(
        message_envelope("pnid-live", diner=DINER_B, wamid="wamid.GATE3"),
        ChannelProvider.gupshup,
    )
    assert total() == before
