"""Private, bounded WhatsApp media downloads and Nova-3 transcription."""

from __future__ import annotations

import asyncio
import io
import math
import re
from typing import NamedTuple
from urllib.parse import urlparse

import httpx
import mutagen

from app.channels.meta import GRAPH_VERSION
from app.core import crypto
from app.core.config import settings
from app.models.whatsapp import ChannelProvider


class VoiceError(Exception):
    def __init__(self, reason: str, *, retryable: bool = False):
        self.reason, self.retryable = reason, retryable
        super().__init__(reason)


def _check(response):
    if not response.is_success:
        raise VoiceError("provider_unavailable", retryable=response.status_code == 429 or response.status_code >= 500)


def validate_audio(data: bytes) -> float:
    if len(data) > settings.voice_max_bytes:
        raise VoiceError("too_large")
    try:
        audio = mutagen.File(io.BytesIO(data))
        duration = float(audio.info.length) if audio is not None else 0
    except Exception as exc:
        raise VoiceError("invalid_audio") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise VoiceError("invalid_audio")
    if duration > settings.voice_max_seconds:
        raise VoiceError("too_long")
    return duration


async def download(account, media_id: str, client: httpx.AsyncClient) -> bytes:
    # Never fetch a URL supplied in the webhook or by a diner.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", media_id):
        raise VoiceError("invalid_media_id")
    credentials = crypto.decrypt_json(account.credentials_encrypted)
    if account.provider is ChannelProvider.meta_cloud:
        headers = {"Authorization": f"Bearer {credentials['access_token']}"}
        response = await client.get(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{media_id}",
            headers=headers, params={"phone_number_id": account.phone_number_id},
        )
        _check(response)
        info = response.json()
        if int(info.get("file_size", 0)) > settings.voice_max_bytes:
            raise VoiceError("too_large")
        url = str(info.get("url", ""))
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443) or not (
            host.endswith(".fbsbx.com") or host.endswith(".fbcdn.net")
        ):
            raise VoiceError("untrusted_media_url")
    else:
        if not settings.voice_gupshup_enabled:
            raise VoiceError("provider_not_enabled")
        app_id = account.provider_app_id or ""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", app_id):
            raise VoiceError("invalid_app_id")
        url = f"https://partner.gupshup.io/partner/app/{app_id}/media/{media_id}/"
        headers = {"token": credentials["app_token"]}

    chunks, size = [], 0
    async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
        _check(response)
        for_size = response.headers.get("content-length")
        if for_size and int(for_size) > settings.voice_max_bytes:
            raise VoiceError("too_large")
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > settings.voice_max_bytes:
                raise VoiceError("too_large")
            chunks.append(chunk)
    return b"".join(chunks)


class Transcript(NamedTuple):
    """What the diner said, and what it costs to have asked.

    ⚠️ `seconds` IS RETURNED RATHER THAN DISCARDED BECAUSE DEEPGRAM BILLS BY
    THE MINUTE. `validate_audio` has always measured it — it is the check that
    refuses an over-long note before a billable request is made — and throwing
    it away afterwards is what left voice as the one metered vendor in this
    system with no accounting at all. `app/core/limits.py` bounds the LLM bill
    by summing `llm_calls`; this is the equivalent number for voice, and the
    UltraAdmin tracker is what reads it.
    """

    text: str
    seconds: float


async def transcribe(account, media_id: str, keyterms: list[str]) -> Transcript:
    if not settings.deepgram_api_key:
        raise VoiceError("not_configured")
    try:
        async with asyncio.timeout(50), httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            data = await download(account, media_id, client)
            seconds = validate_audio(data)
            params = [("model", "nova-3"), ("language", settings.deepgram_language), ("smart_format", "true")]
            # A conservative byte budget stays below Deepgram's 500-token cap,
            # including non-ASCII dish names. Never include diner/address data.
            budget = 400
            for term in keyterms[:30]:
                cost = len(term.encode("utf-8"))
                if not term or cost > budget:
                    continue
                params.append(("keyterm", term))
                budget -= cost
            response = await client.post(
                "https://api.deepgram.com/v1/listen", params=params, content=data,
                headers={"Authorization": f"Token {settings.deepgram_api_key}",
                         "Content-Type": "application/octet-stream"},
            )
            _check(response)
            result = response.json()
            alternative = result["results"]["channels"][0]["alternatives"][0]
            text = str(alternative.get("transcript", "")).strip()
            confidence = float(alternative.get("confidence", 0))
            if not text or not math.isfinite(confidence) or confidence < settings.voice_min_confidence:
                raise VoiceError("unclear_audio")
            if len(text) > 4000:
                raise VoiceError("transcript_too_long")
            return Transcript(text, seconds)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise VoiceError("provider_unavailable", retryable=True) from exc
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise VoiceError("invalid_provider_response") from exc


def refusal(reason: str) -> str:
    if reason in {"too_long", "too_large"}:
        return f"Please send a shorter voice note (under {settings.voice_max_seconds} seconds). Nothing was added."
    if reason == "unclear_audio":
        return "I couldn't hear the order clearly. Please repeat it or type the items. Nothing was added."
    return "I couldn't process that voice note. Please type your order or use the menu. Nothing was added."
