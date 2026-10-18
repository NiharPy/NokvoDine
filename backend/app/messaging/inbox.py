"""Persist before ACK; process each conversation in database arrival order."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.channels import payloads, registry, routing
from app.core import crypto
from app.core.observability import (
    INBOUND_PENDING,
    beat,
    capture_loop_error,
    due,
    register_loop,
)
from app.core.db import as_utc
from app.core.config import settings
from app.models.inbound import InboundMessage
from app.models.menu import MenuItem
from app.models.messaging import MessageStatus, ProcessedMessage
from app.models.restaurant import Restaurant
from app.models.whatsapp import ChannelProvider, WhatsAppAccount
from app.messaging import gate

log = logging.getLogger("nokvo.inbox")
# Review keeps the failed delivery's evidence and deduplication claim, but it
# must not hold the customer's future messages behind an unprocessable head.
ACTIVE = ("pending", "processing")

#: ⚠️ THE FOURTEENTH LOOP, AND THE ONE THAT HAD NO HEARTBEAT.
#: `app/core/observability.py` argues that a background loop dying silently is
#: this architecture's worst failure mode, and names the notifier — the
#: OUTBOUND half — as the example. This worker is the INBOUND half and was
#: missing from that list: if this task dies, webhooks still return 200, rows
#: still land in `inbound_messages`, and NOBODY IS EVER ANSWERED AGAIN, while
#: `/ready` reports ok and `BackgroundLoopStalled` has no series to fire on.
LOOP = "inbox"

#: ⚠️ NOT THE 0.5s SLEEP BETWEEN PASSES, AND THE DIFFERENCE MATTERS.
#: `drain_once` walks every waiting partition and `_process` runs the whole
#: chat pipeline for each — a Deepgram transcription and an LLM turn. One tick
#: on a busy night legitimately runs for tens of seconds, so an interval taken
#: from the sleep would put the stale threshold at 1.5s and fire
#: `BackgroundLoopStalled` against a loop that is working perfectly, and flap
#: `/ready` to 503 while it did. `app/core/observability.py:stale_loops` makes
#: exactly this argument for its factor of three: a readiness check that flaps
#: on ordinary latency gets muted, which costs more than it catches.
#:
#: So `beat` is ALSO stamped per partition inside `drain_once`, which means the
#: heartbeat advances THROUGH a long tick rather than only at the end of one.
#: With that, the only thing 30s (stale at 90s) has to cover is a single
#: message taking longer than a minute and a half, which is past every timeout
#: on that path.
INTERVAL = 30.0


def envelope(phone, message):
    return {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": phone}, "messages": [message],
    }}]}]}


async def enqueue(db, payload, provider) -> int:
    count = 0
    for phone, _, message in routing.iter_messages(payload):
        message_id, diner = str(message.get("id", "")), str(message.get("from", ""))
        if not message_id or not diner or not phone or len(message_id) > 200 or len(diner) > 32:
            continue
        partition = hashlib.sha256(f"{phone}:{diner}".encode()).hexdigest()
        # Provider-controlled transport fields only, no internal preparation flags.
        kept = {key: value for key, value in message.items() if not key.startswith("_")}
        encrypted = crypto.encrypt_json({"phone": phone, "message": kept})
        # Recorded HERE rather than derived later, because `_process` rewrites an
        # audio message into a text one the moment it is transcribed — after
        # which nothing in the row remembers it arrived as a voice note.
        kind = str(message.get("type") or "")[:24] or None
        try:
            async with db.begin_nested():
                db.add(InboundMessage(provider_message_id=message_id, provider=provider.value,
                                      partition=partition, payload_encrypted=encrypted, kind=kind))
                await db.flush()
            count += 1
        except IntegrityError:
            pass
    await db.commit()
    return count


def _finish(row, status: str) -> None:
    """End a row: terminal status, payload erased, stamped.

    ⚠️ ONE FUNCTION SO `completed_at` CANNOT BE FORGOTTEN. Five places below
    reach a terminal state, and a stamp missing from any one of them would not
    fail — it would quietly make the queue-lag number on the tracker a lie,
    which is worse than not having it. Same discipline as
    `onboarding/service.py:_repair_blocked`.
    """
    row.status = status
    row.payload_encrypted = ""
    row.completed_at = datetime.now(UTC)


async def _tick(db, restaurant_id: int | None, message_id: str) -> None:
    """Send the read receipt BEFORE transcribing, not after it.

    ⚠️ **THE DINER WATCHES AN UNTICKED MESSAGE FOR THE WHOLE TRANSCRIPTION.**
    `app/api/webhooks.py` marks a message read as its first act under the gate,
    and for a typed message that is immediate. A voice note only reaches that
    line AFTER `transcribe` returns — up to two Deepgram requests behind a
    50-second timeout — so the one surface that tells a diner they were heard
    at all stays blank for exactly as long as the product is working hardest.
    Someone who has just spoken their order and sees nothing re-sends it, and
    §125 named this and left it open.

    Best-effort in the strongest sense. `Channel.mark_read` already swallows
    its own `SendError`; this swallows everything else, because a courtesy must
    never cost somebody their order. Marking one id read twice — here, and
    again inside `handle_inbound` — is idempotent on both providers.

    ⚠️ CALLED ONLY WHERE A TRANSCRIPTION IS ABOUT TO HAPPEN, which is what
    keeps it on the right side of the gate. `app/api/webhooks.py` withholds the
    receipt from a paused conversation on purpose — "silence means silence, and
    on a Coexistence number the owner's own app ticks the message when they
    read it" — and both call sites below sit under that same check.
    """
    if not message_id:
        return
    try:
        channel = (
            registry.platform_channel()
            if restaurant_id is None
            else await registry.provider_for(db, restaurant_id)
        )
        if channel is not None:
            await channel.mark_read(message_id)
    except Exception:  # noqa: BLE001 — a read receipt is never worth a failure
        log.debug(
            "could not mark %s read before transcribing", message_id, exc_info=True
        )


class InboxWorker:
    def __init__(self, sessions):
        self.sessions = sessions
        self.task = None
        self.stopping = asyncio.Event()
        self.local_lock = asyncio.Lock()

    async def start(self):
        if settings.voice_ordering_enabled and not settings.inbound_queue_enabled:
            raise RuntimeError("Voice ordering requires INBOUND_QUEUE_ENABLED")
        if not settings.inbound_queue_enabled:
            # ⚠️ LOGGED, BECAUSE THIS SWITCHES OFF THE INBOUND HALF OF THE
            # PRODUCT. Returning silently meant a mistyped or missing
            # `INBOUND_QUEUE_ENABLED` looked exactly like a healthy boot:
            # webhooks still 200, rows still land in `inbound_messages`, and
            # nothing ever drains them. No heartbeat is registered on this
            # path on purpose — a loop that was never meant to run must not
            # alert as a dead one.
            log.warning(
                "inbound queue disabled (INBOUND_QUEUE_ENABLED is false) — "
                "queued messages will not be drained and no diner will be "
                "answered"
            )
            return
        if not crypto.configured():
            raise RuntimeError("Inbound queue requires the credentials encryption key")
        # ⚠️ BEFORE THE TASK EXISTS, so a worker that dies on its first tick is
        # a STALE heartbeat rather than a missing series — an alert cannot fire
        # on a metric that was never created. See `register_loop`.
        register_loop(LOOP, INTERVAL)
        self.task = asyncio.create_task(self._run(), name="whatsapp-inbox")

    async def stop(self):
        self.stopping.set()
        if self.task:
            # Let a current mutation finish; cancelling it creates unknown outcomes.
            await self.task

    async def _run(self):
        while not self.stopping.is_set():
            try:
                await self.drain_once()
            except Exception as exc:
                log.exception("inbound drain failed; queued work retained")
                # Counted, and reported to Sentry at most once an hour for this
                # loop, exactly as the other thirteen do.
                capture_loop_error(LOOP, exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding"; `nokvo_loop_errors_total` is what says it is
                # unhappy.
                beat(LOOP)
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=0.5)
            except TimeoutError:
                pass

    async def drain_once(self):
        async with self.local_lock, self.sessions() as locks:
            ids = (await locks.execute(select(func.min(InboundMessage.id)).where(
                InboundMessage.status.in_(ACTIVE)
            ).group_by(InboundMessage.partition).order_by(func.min(InboundMessage.id)))).scalars().all()
            # ⚠️ THE ROWS, NOT `len(ids)`. The select above collapses each
            # conversation to its OLDEST waiting message, so its length is a
            # count of busy conversations — which is what this loop processes,
            # and is not the backlog. Ten diners with fifty queued messages
            # each would read as 10.
            #
            # Include quarantined deliveries in the operator's backlog even
            # though they no longer block runnable work for that conversation.
            if due("inbound_pending"):
                INBOUND_PENDING.set(
                    await locks.scalar(
                        select(func.count())
                        .select_from(InboundMessage)
                        .where(InboundMessage.status.in_(ACTIVE + ("needs_review",)))
                    )
                    or 0
                )
            for identifier in ids:
                row = await locks.get(InboundMessage, identifier)
                # ⚠️ `as_utc`, NOT `.replace(tzinfo=UTC)`. asyncpg returns AWARE
                # datetimes and `.replace` RELABELS one rather than converting
                # it — the bug `app/core/db.py:as_utc` exists to end, having
                # landed three times already. Harmless while the session is
                # UTC, wrong the moment it is not.
                if as_utc(row.available_at) > datetime.now(UTC):
                    continue
                key = int(row.partition[:15], 16)
                postgres = locks.bind.dialect.name == "postgresql"
                if postgres and not (await locks.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})).scalar():
                    continue
                try:
                    await self._process(identifier)
                finally:
                    if postgres:
                        await locks.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                    # ⚠️ PER PARTITION, NOT JUST PER TICK. A drain working
                    # through a backlog of conversations is alive, and the
                    # heartbeat has to say so while it is still working — see
                    # `INTERVAL`. In the `finally` for the same reason the
                    # tick-level beat is: a message that raised still proves
                    # the loop is running.
                    beat(LOOP)
                if self.stopping.is_set():
                    break

    async def _process(self, identifier):
        from app.api.webhooks import handle_inbound
        from app.chat.voice import VoiceError, refusal, transcribe
        from app.cart.idempotency import IdempotencyGuard

        async with self.sessions() as db:
            row = await db.get(InboundMessage, identifier)
            if row.status not in ("pending", "processing"):
                return
            processed = (await db.execute(select(ProcessedMessage).where(
                ProcessedMessage.provider_message_id == row.provider_message_id))).scalar_one_or_none()
            if processed:
                unknown = processed.status is MessageStatus.received or (
                    processed.status is MessageStatus.failed and bool(processed.error)
                )
                _finish(row, "needs_review" if unknown else "done")
                await db.commit()
                return
            data = crypto.decrypt_json(row.payload_encrypted)
            message, phone = data["message"], data["phone"]
            diner = message["from"]
            restaurant_id = await routing.resolve_tenant(db, phone)
            row.attempts += 1
            row.status = "processing"
            await db.commit()
            # Read inside the audio branch below, and kept out here so the
            # refusal handler can word itself in the same language. Text
            # messages never touch it and pay for no extra query.
            voice_language: str | None = None
            try:
                if message.get("type") == "audio" and restaurant_id is None:
                    # ---- a voice note on NOKVO's own number
                    #
                    # ⚠️ THIS BRANCH IS WHY VOICE ON THE FRONT DOOR DID NOTHING
                    # AT ALL. The condition below used to read
                    # `restaurant_id is not None`, and the platform number
                    # resolves to no tenant by definition — so an audio message
                    # skipped transcription entirely, reached
                    # `platform_bot.words_of` as a message with no text, and was
                    # answered with the greeting. A diner who spoke their
                    # craving got "what are you hungry for?" back, which is the
                    # worst possible reply to somebody who has just said it.
                    #
                    # ⚠️ AND IT IS GUARDED BY THE PHONE NUMBER, NOT ONLY BY THE
                    # MISSING TENANT. Both conditions in that order, exactly as
                    # `app/api/webhooks.py` does it: an unroutable number that
                    # is not ours must not have its media fetched with NOKVO's
                    # own access token.
                    if phone and phone == settings.platform_phone_number_id:
                        from app.chat.voice import platform_sender
                        from app.platform_bot.understand import VOICE_KEYTERMS

                        sender = platform_sender()
                        if not settings.voice_ordering_enabled:
                            raise VoiceError("not_enabled")
                        if sender is None:
                            raise VoiceError("not_configured")
                        # ⚠️ NO `voice_language` TO READ, AND NOTHING TO READ IT
                        # FROM. The restaurant path passes
                        # `Restaurant.voice_language` to decide which Deepgram
                        # request is made FIRST. There is no restaurant here, so
                        # this passes None and `transcribe` follows
                        # `DEEPGRAM_LANGUAGE` — and, crucially, still retries
                        # with the other setting when the first is unsure. The
                        # Telugu/Hindi pair works on this number for the same
                        # reason it works at every restaurant: the fallback,
                        # not the configuration.
                        await _tick(db, None, row.provider_message_id)
                        transcript = await transcribe(
                            sender,
                            str((message.get("audio") or {}).get("id", "")),
                            VOICE_KEYTERMS,
                            language=None,
                        )
                        row.audio_seconds = transcript.seconds
                        message = {"id": message["id"], "from": diner,
                                   "type": "text",
                                   "text": {"body": transcript.text},
                                   "_source": "voice"}
                        data["message"] = message
                        row.payload_encrypted = crypto.encrypt_json(data)
                        await db.commit()
                elif message.get("type") == "audio" and restaurant_id is not None:
                    allowed = await gate.bot_enabled(db, restaurant_id) and not await gate.paused(db, restaurant_id, diner)
                    if allowed:
                        account = (await db.execute(select(WhatsAppAccount).where(
                            WhatsAppAccount.restaurant_id == restaurant_id))).scalar_one_or_none()
                        # §227: no tenant cohort — the deployment switch is
                        # the whole gate.
                        if not settings.voice_ordering_enabled:
                            raise VoiceError("not_enabled")
                        if account is None or account.provider.value != row.provider:
                            raise VoiceError("provider_mismatch")
                        names = list((await db.execute(select(MenuItem.name).where(
                            MenuItem.restaurant_id == restaurant_id, MenuItem.available.is_(True)
                        ).order_by(MenuItem.sort_order, MenuItem.id).limit(30))).scalars())
                        # ⚠️ THE FIRST ATTEMPT, NOT THE ONLY ONE. No single
                        # Deepgram request understands both Telugu and Hindi, so
                        # `transcribe` retries with the other setting when this
                        # one is unsure — see `_FALLBACK` there. NULL follows
                        # `DEEPGRAM_LANGUAGE`.
                        voice_language = await db.scalar(select(
                            Restaurant.voice_language
                        ).where(Restaurant.id == restaurant_id))
                        await _tick(db, restaurant_id, row.provider_message_id)
                        transcript = await transcribe(
                            account,
                            str((message.get("audio") or {}).get("id", "")),
                            names,
                            language=voice_language,
                        )
                        # What Deepgram will bill for, kept before the payload is
                        # erased — see `InboundMessage.audio_seconds`.
                        row.audio_seconds = transcript.seconds
                        message = {"id": message["id"], "from": diner, "type": "text",
                                   "text": {"body": transcript.text}, "_source": "voice"}
                        data["message"] = message
                        row.payload_encrypted = crypto.encrypt_json(data)
                        await db.commit()
                await handle_inbound(envelope(phone, message), ChannelProvider(row.provider))
                # The handler catches some failures itself. A claimed-but-failed
                # mutation is operator work, not a job to replay blindly.
                processed = (await db.execute(select(ProcessedMessage).where(
                    ProcessedMessage.provider_message_id == row.provider_message_id
                ).execution_options(populate_existing=True))).scalar_one_or_none()
                unknown = processed and (processed.status is MessageStatus.received or (
                    processed.status is MessageStatus.failed and bool(processed.error)
                ))
                if not unknown:
                    # ⚠️ `error` IS WHY A ROW ENDED, NOT A LOG OF ITS ATTEMPTS.
                    # A retryable `provider_unavailable` that succeeded on the
                    # second try would otherwise stay on a finished row, and the
                    # tracker — which reads a non-null error as a refusal —
                    # would count a voice note that worked as one that failed.
                    row.error = None
                _finish(row, "needs_review" if unknown else "done")
                await db.commit()
            except VoiceError as exc:
                row.error = exc.reason
                if exc.retryable and row.attempts < 3:
                    row.status = "pending"
                    row.available_at = datetime.now(UTC) + timedelta(seconds=2 ** row.attempts)
                elif restaurant_id is None:
                    # ---- the same failure, on NOKVO's own number
                    #
                    # ⚠️ A SEPARATE ARM BECAUSE EVERY PIECE OF THE ONE BELOW
                    # NEEDS A RESTAURANT. `provider_for` returns a NullChannel
                    # for a null tenant and would swallow the apology;
                    # `RecordingChannel` records a bot send against a
                    # restaurant; `IdempotencyGuard` guards a cart mutation.
                    # None of the three has a meaning here, and this number has
                    # no cart to reassure anybody about — so it says what to do
                    # next instead, in the register the diner last typed in.
                    from app.platform_bot import copy as platform_copy, memory

                    channel = registry.platform_channel()
                    if channel is not None:
                        known = await memory.recall(diner)
                        await channel.send(payloads.text(
                            diner,
                            platform_copy.voice_refusal(
                                exc.reason,
                                settings.voice_max_seconds,
                                known.language,
                            ),
                        ))
                    else:
                        log.warning(
                            "a voice note failed on the platform number and no "
                            "platform credentials are configured to apologise with"
                        )
                    _finish(row, "done")
                else:
                    # No mutation occurred; record the customer-service window
                    # and send an honest, deterministic retry prompt.
                    await IdempotencyGuard(db).claim(row.provider_message_id, restaurant_id, diner)
                    channel = gate.RecordingChannel(await registry.provider_for(db, restaurant_id), session_factory=self.sessions)
                    await channel.send(payloads.text(
                        diner, refusal(exc.reason, voice_language)
                    ))
                    await IdempotencyGuard(db).complete(row.provider_message_id, MessageStatus.ignored)
                    _finish(row, "done")
                await db.commit()
            except Exception:
                # Recover on the next drain. The processed-message guard above
                # decides whether that retry is safe, including after restart.
                row.error = "processing_error"
                row.status = "pending" if row.attempts < 3 else "needs_review"
                row.available_at = datetime.now(UTC) + timedelta(seconds=5)
                if row.status == "needs_review":
                    _finish(row, "needs_review")
                await db.commit()
                log.exception("inbound processing failed for job %s", identifier)
