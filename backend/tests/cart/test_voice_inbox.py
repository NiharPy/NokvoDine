import io
import wave
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.api import webhooks
from app.cart.idempotency import IdempotencyGuard
from app.chat import voice
from app.core import crypto
from app.core.config import settings
from app.messaging.inbox import InboxWorker, enqueue, envelope
from app.models.inbound import InboundMessage
from app.models.messaging import MessageStatus, ProcessedMessage
from app.models.whatsapp import ChannelProvider
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat  # noqa: F401


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    monkeypatch.setattr(settings, "voice_ordering_enabled", True)
    monkeypatch.setattr(settings, "inbound_queue_enabled", True)
    monkeypatch.setattr(settings, "deepgram_api_key", "test-deepgram")
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def recording(seconds=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0\0" * int(8000 * seconds))
    return buffer.getvalue()


def message(identifier, *, audio=False):
    return {"id": identifier, "from": DINER, "type": "audio" if audio else "text",
            "audio": {"id": "123", "mime_type": "audio/ogg"},
            "text": {"body": "add a coke"}}


def test_audio_duration_checked_before_billable_request(monkeypatch):
    monkeypatch.setattr(settings, "voice_max_seconds", 1)
    assert voice.validate_audio(recording(0.5)) == 0.5
    with pytest.raises(voice.VoiceError, match="too_long"):
        voice.validate_audio(recording(2))
    with pytest.raises(voice.VoiceError, match="invalid_audio"):
        voice.validate_audio(b"not audio")


async def test_nova_multilingual_binary_request_and_confidence(monkeypatch):
    audio = recording()
    calls = []
    def transport(request):
        calls.append(request)
        if request.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/media", "file_size": len(audio)})
        if request.url.host == "lookaside.fbsbx.com":
            return httpx.Response(200, content=audio)
        assert request.url.host == "api.deepgram.com"
        assert request.url.params["model"] == "nova-3"
        assert request.url.params["language"] == "multi"
        assert request.url.params.get_list("keyterm") == ["Chicken 65", "Butter Naan"]
        assert request.headers["Authorization"] == "Token test-deepgram"
        assert request.content == audio
        return httpx.Response(200, json={"results": {"channels": [{"alternatives": [
            {"transcript": "two butter naan", "confidence": 0.98}
        ]}]}})
    original = httpx.AsyncClient
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(transport), **kwargs))
    account = SimpleNamespace(provider=ChannelProvider.meta_cloud, phone_number_id="phone",
                             credentials_encrypted=crypto.encrypt_json({"access_token": "meta-token"}))
    # ⚠️ THE DURATION COMES BACK WITH THE WORDS. `validate_audio` measures it to
    # refuse an over-long note before a billable request is made; RETURNING it is
    # what lets the UltraAdmin tracker say what Deepgram was billed for, and the
    # one-second fixture is what makes that number checkable here.
    assert await voice.transcribe(account, "123", ["Chicken 65", "Butter Naan"]) == (
        "two butter naan", 1.0
    )
    assert len(calls) == 3


@pytest.mark.parametrize("url", ["http://lookaside.fbsbx.com/a", "https://127.0.0.1/a", "https://fbsbx.com.evil.test/a"])
async def test_media_url_cannot_probe_internal_hosts(url):
    account = SimpleNamespace(provider=ChannelProvider.meta_cloud, phone_number_id="phone",
        credentials_encrypted=crypto.encrypt_json({"access_token": "secret"}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"url": url}))) as client:
        with pytest.raises(voice.VoiceError, match="untrusted_media_url"):
            await voice.download(account, "123", client)


async def test_inbox_encrypted_deduplicated_and_erased_after_processing(chat, sessions, db, monkeypatch):
    payload = envelope("flow-phone", message("queued1"))
    assert await enqueue(db, payload, ChannelProvider.gupshup) == 1
    assert await enqueue(db, payload, ChannelProvider.gupshup) == 0
    row = (await db.execute(select(InboundMessage))).scalar_one()
    assert "add a coke" not in row.payload_encrypted
    seen = []
    async def handle(payload, provider):
        seen.extend(webhooks.routing.iter_messages(payload))
    monkeypatch.setattr(webhooks, "handle_inbound", handle)
    await InboxWorker(sessions).drain_once()
    await db.refresh(row)
    assert len(seen) == 1
    assert row.status == "done" and not row.payload_encrypted


async def test_audio_retry_blocks_later_text_in_same_conversation(chat, sessions, db, monkeypatch):
    for identifier, audio in [("voice1", True), ("text2", False)]:
        await enqueue(db, envelope("flow-phone", message(identifier, audio=audio)), ChannelProvider.gupshup)
    calls, seen = [], []
    async def transcribe(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise voice.VoiceError("provider_unavailable", retryable=True)
        return voice.Transcript("two butter naan", 4.5)
    async def handle(payload, provider):
        seen.append(next(webhooks.routing.iter_messages(payload))[2])
    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)
    worker = InboxWorker(sessions)
    await worker.drain_once()
    assert not seen
    first = (await db.execute(select(InboundMessage).order_by(InboundMessage.id))).scalars().first()
    first.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    await worker.drain_once()
    await worker.drain_once()
    assert [m["id"] for m in seen] == ["voice1", "text2"]
    assert seen[0]["text"]["body"] == "two butter naan"


async def test_prepared_transcript_survives_retry_without_second_stt(chat, sessions, db, monkeypatch):
    await enqueue(db, envelope("flow-phone", message("retry", audio=True)), ChannelProvider.gupshup)
    stt_calls, handler_calls = [], []
    async def transcribe(*args, **kwargs):
        stt_calls.append(1)
        return voice.Transcript("two butter naan", 4.5)
    async def handle(*args):
        handler_calls.append(1)
        if len(handler_calls) == 1:
            raise RuntimeError("before claim")
    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)
    worker = InboxWorker(sessions)
    await worker.drain_once()
    first = (await db.execute(select(InboundMessage))).scalar_one()
    first.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    await worker.drain_once()
    assert len(stt_calls) == 1 and len(handler_calls) == 2


async def test_unknown_mutation_outcome_is_not_replayed(chat, sessions, db, monkeypatch):
    await enqueue(db, envelope("flow-phone", message("unknown")), ChannelProvider.gupshup)
    await IdempotencyGuard(db).claim("unknown", chat.account.restaurant_id, DINER)
    async def forbidden(*args):
        pytest.fail("must not replay an unknown mutation")
    monkeypatch.setattr(webhooks, "handle_inbound", forbidden)
    await InboxWorker(sessions).drain_once()
    row = (await db.execute(select(InboundMessage))).scalar_one()
    assert row.status == "needs_review"


@pytest.mark.parametrize("failure", ["crash", "caught", "failed"])
async def test_quarantined_delivery_does_not_silence_future_messages(
    chat, sessions, db, monkeypatch, failure,
):
    """A claimed failure is never replayed, but fresh messages still run."""
    for identifier in ("bad", "hi-1", "hi-2"):
        await enqueue(db, envelope("flow-phone", message(identifier)), ChannelProvider.gupshup)
    other = {**message("other-customer"), "from": "919999999998"}
    await enqueue(db, envelope("flow-phone", other), ChannelProvider.gupshup)
    seen = []

    async def handle(payload, provider):
        incoming = next(webhooks.routing.iter_messages(payload))[2]
        identifier = incoming["id"]
        seen.append(identifier)
        async with sessions() as session:
            guard = IdempotencyGuard(session)
            assert await guard.claim(identifier, chat.account.restaurant_id, incoming["from"])
            if identifier == "bad":
                if failure == "failed":
                    await guard.fail(identifier, "pipeline error")
                elif failure == "crash":
                    raise RuntimeError("crash after claim")
                return
            await guard.complete(identifier)

    monkeypatch.setattr(webhooks, "handle_inbound", handle)
    # Recreate the worker between passes, as on a process restart.
    for _ in range(5):
        await InboxWorker(sessions).drain_once()
        async with sessions() as session:
            bad = (await session.execute(select(InboundMessage).where(
                InboundMessage.provider_message_id == "bad"))).scalar_one()
            if bad.status == "pending":
                # Advance past the retry delay without making the test sleep.
                bad.available_at = datetime.now(UTC) - timedelta(seconds=1)
                await session.commit()
    rows = (await db.execute(select(InboundMessage).order_by(InboundMessage.id)
                            .execution_options(populate_existing=True))).scalars().all()
    assert [row.status for row in rows] == ["needs_review", "done", "done", "done"]
    assert seen.count("bad") == 1
    assert seen.index("hi-1") < seen.index("hi-2")
    assert "other-customer" in seen
    assert all(not row.payload_encrypted and row.completed_at for row in rows)
    claim = (await db.execute(select(ProcessedMessage).where(
        ProcessedMessage.provider_message_id == "bad"))).scalar_one()
    assert claim.status == (MessageStatus.failed if failure == "failed" else MessageStatus.received)
    # Provider redelivery still cannot re-enqueue the failed mutation.
    assert await enqueue(db, envelope("flow-phone", message("bad")), ChannelProvider.gupshup) == 0


async def test_exhausted_unclaimed_failure_does_not_block_next_message(
    chat, sessions, db, monkeypatch,
):
    for identifier in ("poison", "fresh"):
        await enqueue(db, envelope("flow-phone", message(identifier)), ChannelProvider.gupshup)
    first = (await db.execute(select(InboundMessage).order_by(InboundMessage.id))).scalars().first()
    first.attempts = 2
    await db.commit()
    seen = []

    async def handle(payload, provider):
        identifier = next(webhooks.routing.iter_messages(payload))[2]["id"]
        if identifier == "poison":
            raise RuntimeError("cannot process this delivery")
        seen.append(identifier)

    monkeypatch.setattr(webhooks, "handle_inbound", handle)
    worker = InboxWorker(sessions)
    await worker.drain_once()
    await worker.drain_once()
    await db.refresh(first)
    assert first.status == "needs_review" and first.attempts == 3
    assert seen == ["fresh"]


async def test_unclear_audio_asks_for_repeat_without_pipeline(chat, sessions, db, monkeypatch):
    await enqueue(db, envelope("flow-phone", message("unclear", audio=True)), ChannelProvider.gupshup)
    async def transcribe(*args, **kwargs):
        raise voice.VoiceError("unclear_audio")
    async def forbidden(*args):
        pytest.fail("unclear audio must not reach cart processing")
    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", forbidden)
    await InboxWorker(sessions).drain_once()
    assert "Nothing was added" in str(chat.recorder.sent)
    row = (await db.execute(select(InboundMessage))).scalar_one()
    assert row.status == "done"


async def test_the_row_remembers_it_was_a_voice_note(chat, sessions, db, monkeypatch):
    """⚠️ WITHOUT THIS THE TRACKER COULD ONLY EVER COUNT FAILURES.

    `_process` rewrites an audio message into a text one the moment it is
    transcribed, and `_finish` then erases the payload. A refusal leaves `error`
    behind; a SUCCESS left nothing at all, so a finished voice note and a
    finished typed one were indistinguishable. `kind` is stamped at enqueue and
    `audio_seconds` before the erasure.
    """
    await enqueue(db, envelope("flow-phone", message("spoken", audio=True)), ChannelProvider.gupshup)

    row = (await db.execute(select(InboundMessage))).scalar_one()
    assert row.kind == "audio"

    async def transcribe(*args, **kwargs):
        return voice.Transcript("two butter naan", 7.5)
    async def handle(*args):
        return None
    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)

    await InboxWorker(sessions).drain_once()

    row = (await db.execute(select(InboundMessage).execution_options(
        populate_existing=True))).scalar_one()
    assert (row.status, row.error) == ("done", None)
    assert row.audio_seconds == 7.5
    assert row.payload_encrypted == ""
    # Queue lag is only measurable because a finished row is stamped.
    assert row.completed_at is not None


async def test_a_retryable_failure_that_later_succeeds_is_not_a_refusal(
    chat, sessions, db, monkeypatch
):
    """⚠️ `error` IS WHY A ROW ENDED, NOT A LOG OF ITS ATTEMPTS.

    The tracker reads a non-null error on a finished row as a refusal. A note
    that hit `provider_unavailable` once and then went through would otherwise
    be counted as a voice note that failed, on a page whose entire job is to say
    how many did.
    """
    await enqueue(db, envelope("flow-phone", message("flaky", audio=True)), ChannelProvider.gupshup)
    calls = []
    async def transcribe(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise voice.VoiceError("provider_unavailable", retryable=True)
        return voice.Transcript("two butter naan", 3.0)
    async def handle(*args):
        return None
    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)

    worker = InboxWorker(sessions)
    await worker.drain_once()

    row = (await db.execute(select(InboundMessage))).scalar_one()
    assert (row.status, row.error) == ("pending", "provider_unavailable")

    row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    await worker.drain_once()

    row = (await db.execute(select(InboundMessage).execution_options(
        populate_existing=True))).scalar_one()
    assert (row.status, row.error) == ("done", None)


async def test_the_voice_note_is_ticked_before_the_transcription_not_after(
    chat, sessions, db, monkeypatch
):
    """⚠️ THE ONLY THING THAT TELLS A DINER THEY WERE HEARD, AND IT CAME LAST.

    `app/api/webhooks.py` marks a message read as its first act under the gate,
    which is immediate for a typed message. A voice note reaches that line only
    after `transcribe` returns — up to two Deepgram requests behind a 50-second
    timeout — so the tick arrived after the whole wait instead of before it, and
    somebody who has just spoken their order and sees nothing re-sends it.

    Asserted as an ORDER rather than as a call count, because a receipt that
    goes out after the transcript is the bug this is about and would satisfy any
    weaker assertion.
    """
    await enqueue(
        db,
        envelope("flow-phone", message("ticked", audio=True)),
        ChannelProvider.gupshup,
    )

    order = []

    async def mark_read(message_id):
        order.append(("read", message_id))

    monkeypatch.setattr(chat.recorder, "mark_read", mark_read)

    async def transcribe(*args, **kwargs):
        order.append(("transcribed", None))
        return voice.Transcript("two butter naan", 4.0)

    async def handle(*args):
        return None

    monkeypatch.setattr(voice, "transcribe", transcribe)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)

    await InboxWorker(sessions).drain_once()

    assert order[0] == ("read", "ticked")
    assert ("transcribed", None) in order


async def test_a_paused_conversation_is_not_ticked(chat, sessions, db, monkeypatch):
    """⚠️ SILENCE MEANS SILENCE, AND A TICK IS NOT SILENT.

    `app/api/webhooks.py` withholds the read receipt from a gated conversation
    on purpose: on a Coexistence number the owner's own app ticks the message
    when THEY read it, and a tick from the platform would be narrating over
    them. The early receipt sits under the same gate, so an owner who has taken
    the conversation back is not contradicted by it — and nothing is sent to
    Deepgram for a conversation nobody is answering.
    """
    from app.messaging import gate

    await enqueue(
        db,
        envelope("flow-phone", message("paused", audio=True)),
        ChannelProvider.gupshup,
    )
    await gate.pause(db, chat.account.restaurant_id, DINER)
    await db.commit()

    touched = []

    async def mark_read(message_id):
        touched.append(message_id)

    async def forbidden(*args, **kwargs):
        pytest.fail("a paused conversation must not reach Deepgram")

    async def handle(*args):
        return None

    monkeypatch.setattr(chat.recorder, "mark_read", mark_read)
    monkeypatch.setattr(voice, "transcribe", forbidden)
    monkeypatch.setattr(webhooks, "handle_inbound", handle)

    await InboxWorker(sessions).drain_once()

    assert touched == []
