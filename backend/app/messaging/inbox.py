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
            return
        if not crypto.configured():
            raise RuntimeError("Inbound queue requires the credentials encryption key")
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
            except Exception:
                log.exception("inbound drain failed; queued work retained")
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=0.5)
            except TimeoutError:
                pass

    async def drain_once(self):
        async with self.local_lock, self.sessions() as locks:
            ids = (await locks.execute(select(func.min(InboundMessage.id)).where(
                InboundMessage.status.in_(ACTIVE)
            ).group_by(InboundMessage.partition).order_by(func.min(InboundMessage.id)))).scalars().all()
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
                if message.get("type") == "audio" and restaurant_id is not None:
                    allowed = await gate.bot_enabled(db, restaurant_id) and not await gate.paused(db, restaurant_id, diner)
                    if allowed:
                        account = (await db.execute(select(WhatsAppAccount).where(
                            WhatsAppAccount.restaurant_id == restaurant_id))).scalar_one_or_none()
                        pilot = not settings.ordering_pilot_restaurant_ids or restaurant_id in settings.ordering_pilot_restaurant_ids
                        if not settings.voice_ordering_enabled or not pilot:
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
