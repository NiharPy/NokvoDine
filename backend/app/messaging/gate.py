"""Whether the bot is allowed to speak — restaurant-wide, and per conversation.

Two independent switches, checked together at the one place both matter:
`app/api/webhooks.py:handle_inbound`, before any reply is composed.

**`bot_enabled`** (`WhatsAppAccount.bot_enabled`) is the owner's console
switch. Restaurant-wide, stays off until turned back on.

**A conversation pause** (`DinerSession.bot_paused_until`) is automatic. It is
set by the echo handler in `app/api/webhooks.py` when the owner is seen
replying to a diner by hand on a Coexistence number — see that handler's
docstring, and `app/models/messaging.py:BotSentMessage`, for why an echo of
our OWN message must never reach `pause()`. It self-expires: nothing sweeps
it, a timestamp in the past simply reads as "not paused" (`paused()` below),
the same shape `app/chat/navigation.py:_expired` already uses for a held
courier quote.

⚠️ NEITHER CHECK IS CACHED. `app/channels/routing.py` and
`app/channels/registry.py` both cache for 60 seconds, which is fine for "which
restaurant owns this number" — that changes on a timescale of onboarding, not
of conversation. A switch whose entire purpose is "stop talking now" cannot
carry a stale minute, especially across the two uvicorn workers this deploys
with, where a process-local cache would not even agree with itself.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.base import Channel
from app.core.db import SessionLocal as _DEFAULT_SESSION_FACTORY
from app.models.messaging import BotSentMessage, DinerSession, ProcessedMessage
from app.models.whatsapp import WhatsAppAccount

log = logging.getLogger("nokvo.messaging.gate")

#: How long an owner's own reply silences the bot in that one conversation.
#: Sliding — each fresh owner message calls `pause()` again and pushes this
#: window out FROM THAT MESSAGE, so a conversation the owner is actively
#: running never reopens under them mid-sentence. One constant for every
#: restaurant: nothing here is per-tenant configuration, so nothing here is a
#: setting anybody has to have an opinion about.
#:
#: ⚠️ **TWO MINUTES SINCE README §180, DOWN FROM TEN, AND THE NUMBER WAS
#: MEASURED RATHER THAN CHOSEN.** Diagnose → gated found this firing 22 times
#: in six hours on a single restaurant — a Coexistence number, where every
#: message the owner types in the WhatsApp Business app is echoed back here.
#: At ten minutes and sliding, a handful of hand-typed replies silences the
#: bot for the rest of the morning, and a diner sat at `await_address` for 14
#: days because of it.
#:
#: ⚠️ **THE COST IS REAL AND IT IS THE RIGHT WAY ROUND.** A shorter window
#: means the bot can take a conversation back while the owner is still in it —
#: the thing the original ten minutes was protecting. Two minutes still covers
#: the gap between an owner's consecutive messages, which is what actually
#: matters; it does not cover an owner who walks away mid-conversation, and
#: that diner now gets a bot rather than silence. Silence was the worse of the
#: two.
PAUSE = timedelta(minutes=2)


#: How long after a diner's last inbound message a free-form reply is permitted.
#:
#: ⚠️ **23h45m, NOT 24h, AND THE QUARTER HOUR IS DELIBERATE.** Meta measures the
#: window from the message it received; a send started at 23h59 can be refused
#: on arrival, and "repeated policy violations put the WhatsApp integration — the
#: thing the whole product runs on — at risk". Moved here from
#: `app/messaging/notifier.py` by §209 so a second sender cannot pick a
#: different number.
WINDOW = timedelta(hours=23, minutes=45)


async def within_window(db: AsyncSession, diner_wa_id: str) -> bool:
    """Has this diner messaged us recently enough to be messaged back?

    Reuses `processed_messages`, which already records every inbound delivery
    for idempotency. The newest row for a diner is, by definition, the last time
    they wrote to us — "no new tracking, no new table".

    ⚠️ **ONE PREDICATE, BECAUSE THERE IS NOW MORE THAN ONE SENDER (§209).** This
    was a private method on `Notifier`, which was correct while the queue was
    the only way out. A Flow message cannot go through that queue —
    `Notification.body` is text — so the dine-in resend sends directly, and the
    one thing it must not do is bring its own idea of the window. The gates in
    this module are what make a direct send defensible rather than a second
    sender with no policy at all.
    """
    last = (
        await db.execute(
            select(func.max(ProcessedMessage.received_at)).where(
                ProcessedMessage.diner_wa_id == diner_wa_id
            )
        )
    ).scalar_one_or_none()
    if last is None:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return datetime.now(UTC) - last <= WINDOW


async def bot_enabled(db: AsyncSession, restaurant_id: int) -> bool:
    """The console switch. True (talking) when the restaurant has no account
    row yet — onboarding has not reached WhatsApp, so there is nothing to have
    turned off.
    """
    value = (
        await db.execute(
            select(WhatsAppAccount.bot_enabled).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
    ).scalar_one_or_none()
    return True if value is None else value


async def paused(db: AsyncSession, restaurant_id: int, diner_wa_id: str) -> bool:
    """Whether the owner is currently running this conversation by hand."""
    until = (
        await db.execute(
            select(DinerSession.bot_paused_until).where(
                DinerSession.restaurant_id == restaurant_id,
                DinerSession.diner_wa_id == diner_wa_id,
            )
        )
    ).scalar_one_or_none()
    if until is None:
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return until > datetime.now(UTC)


async def pause(db: AsyncSession, restaurant_id: int, diner_wa_id: str) -> None:
    """Silence the bot in this one conversation for `PAUSE`, from now.

    Get-or-create: the owner may be answering a diner who has no session row
    yet — nothing upstream of an echo has necessarily created one.
    """
    session = (
        await db.execute(
            select(DinerSession).where(
                DinerSession.restaurant_id == restaurant_id,
                DinerSession.diner_wa_id == diner_wa_id,
            )
        )
    ).scalar_one_or_none()
    if session is None:
        session = DinerSession(restaurant_id=restaurant_id, diner_wa_id=diner_wa_id)
        db.add(session)
    session.bot_paused_until = datetime.now(UTC) + PAUSE


#: How long a sent-message id is kept before it is pruned. Only needs to
#: outlive the gap between a send and Meta echoing it back — seconds, in
#: practice — so an hour is generous rather than tight.
_SENT_LEDGER_TTL = timedelta(hours=1)


async def record_sent(db: AsyncSession, provider_message_id: str) -> None:
    """Ledger one id WE sent, in the CALLER'S transaction.

    For a caller that already holds a session doing other writes this batch —
    `Notifier.drain_once`, which sends several tenants' notifications inside
    one session — as opposed to `RecordingChannel`, which never has a session
    of its own to reuse. A SAVEPOINT, not a plain add/commit, for the same
    reason `IdempotencyGuard.claim` uses one: a duplicate id here must not
    force a rollback that expires every other row the caller is holding.
    """
    if not provider_message_id:
        return
    savepoint = await db.begin_nested()
    db.add(BotSentMessage(provider_message_id=provider_message_id))
    try:
        await savepoint.commit()
    except IntegrityError:
        await savepoint.rollback()


async def _record_sent(session_factory, provider_message_id: str) -> None:
    """Ledger one id WE sent, so a later echo of it can be recognised.

    ITS OWN SHORT-LIVED SESSION, DELIBERATELY NOT THE CALLER'S `db`. Nothing
    else writes `bot_sent_messages`, so there is no transaction to join and no
    reason to make `RecordingChannel` depend on whatever session
    `handle_inbound` happens to be mid-transaction with.

    `session_factory` IS A PARAMETER, NOT A MODULE-LEVEL IMPORT USED DIRECTLY
    — same reasoning as `Notifier.__init__(session_factory, ...)`. A caller
    that has swapped its own `SessionLocal` for a test database (every
    `handle_inbound` test does exactly this) needs that swap to reach here
    too, or a send in a test would reach for the real production database.

    ⚠️ PRUNED HERE, ON THE WRITE PATH — NOT IN `app/api/webhooks.py
    :handle_echoes`. A bot reply happens on a far steadier drumbeat than an
    owner's echo: a restaurant whose Coexistence fields are not yet ticked in
    the Meta dashboard would send messages constantly while never producing a
    single echo, and pruning only when an echo arrives would leave this table
    growing unbounded for exactly that restaurant — the fate `processed_messages`
    already has, and the one this table's own docstring says not to repeat.
    """
    if not provider_message_id:
        return
    async with session_factory() as db:
        await db.execute(
            delete(BotSentMessage).where(
                BotSentMessage.sent_at < datetime.now(UTC) - _SENT_LEDGER_TTL
            )
        )
        await record_sent(db, provider_message_id)
        await db.commit()


class RecordingChannel(Channel):
    """Wraps a tenant's `Channel` so every id it sends lands in the ledger.

    Delegation, not inheritance from the concrete provider classes — `send` is
    the only behaviour that changes, and wrapping means `app/api/webhooks.py`
    can install this once, where `registry.provider_for` resolves the real
    channel, rather than threading a ledger write through `_send_cart`,
    `_send_all` and `_reply`, none of which otherwise need to know this table
    exists.
    """

    def __init__(self, inner: Channel, session_factory=None) -> None:
        self._inner = inner
        # Defaults to the real database; the caller overrides it with
        # whatever `SessionLocal` it is itself using — see `_record_sent`.
        self._session_factory = session_factory or _DEFAULT_SESSION_FACTORY
        # `getattr`, not `inner.name`: `Channel.name` carries a class default
        # (`"channel"`), but tests exercising `handle_inbound` commonly pass a
        # minimal double that implements `send`/`mark_read` and nothing more
        # — the same shape `FakeChannel`'s own docstring calls out other tests
        # for predating. This wrapper's whole job is `send`; a display name is
        # not worth failing construction over.
        self.name = getattr(inner, "name", "channel")

    @property
    def configured(self) -> bool:
        return self._inner.configured

    async def send(self, payload: dict) -> str:
        message_id = await self._inner.send(payload)
        await _record_sent(self._session_factory, message_id)
        return message_id

    async def mark_read(self, message_id: str) -> None:
        await self._inner.mark_read(message_id)
