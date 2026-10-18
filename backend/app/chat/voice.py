"""Private, bounded WhatsApp media downloads and Nova-3 transcription."""

from __future__ import annotations

import asyncio
import io
import logging
import math
import re
from typing import NamedTuple
from urllib.parse import urljoin, urlparse

import httpx
import mutagen

from app.channels.meta import GRAPH_VERSION
from app.core import crypto
from app.core.config import settings
from app.models.whatsapp import ChannelProvider

log = logging.getLogger("nokvo.voice")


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


class PlatformSender(NamedTuple):
    """The platform number, shaped like a `WhatsAppAccount` for `download`.

    ⚠️ THE PLATFORM NUMBER HAS NO ROW, AND THAT IS NOT AN OVERSIGHT.
    `app/channels/registry.py:platform_channel` states the rule: "every other
    channel here is built from a `whatsapp_accounts` record belonging to a
    tenant; the platform number belongs to no tenant by definition, and its
    credentials live in the environment." Voice needed the same credentials to
    fetch media, so it gets the same non-row — rather than a fake tenant row,
    which would be a restaurant that exists only to hold a secret and would
    then show up in every query that counts restaurants.

    ⚠️ `credentials` IS PLAINTEXT WHERE AN ACCOUNT'S IS ENCRYPTED, BECAUSE
    THERE IS NOTHING TO DECRYPT. `credentials_encrypted` protects a secret at
    rest in Postgres; this one is already in the process environment, and
    encrypting it here so that `download` could immediately decrypt it would
    add a ceremony that protects nothing and a key that can be wrong.
    """

    credentials: dict
    phone_number_id: str
    provider: ChannelProvider = ChannelProvider.meta_cloud
    provider_app_id: str | None = None


def platform_sender():
    """The platform number as a media source, or None when unconfigured.

    Returns None rather than raising, for the reason `platform_channel` gives:
    the caller has something specific to log — a diner sent a voice note to
    NOKVO's own number and nothing could fetch it — and that is worth telling
    apart from a transcription failure.
    """
    from app.core.config import settings as _settings

    if not (_settings.platform_phone_number_id and _settings.platform_access_token):
        return None
    return PlatformSender(
        credentials={"access_token": _settings.platform_access_token},
        phone_number_id=_settings.platform_phone_number_id,
    )


def _credentials(account) -> dict:
    """The provider secrets for whatever was passed, decrypted if need be.

    One function so the SSRF and size guards in `download` below are reached by
    exactly one code path regardless of where the token came from. A second
    download function for the platform number is how those guards drift apart,
    and they are the guards that keep a diner-supplied media id from becoming a
    request to an address of the sender's choosing.
    """
    plain = getattr(account, "credentials", None)
    if isinstance(plain, dict):
        return plain
    return crypto.decrypt_json(account.credentials_encrypted)


#: Hosts Meta serves WhatsApp media from. NOT widened on suspicion: a hop that
#: lands elsewhere is refused and logged, so the next person has the hostname
#: rather than a theory.
_MEDIA_HOSTS = (".fbsbx.com", ".fbcdn.net")

#: Redirects to follow before giving up. Three is past anything a CDN does and
#: short enough that a redirect loop cannot hold the 50-second budget open.
_MAX_HOPS = 3


def _trusted(url: str) -> str:
    """The URL back, or `untrusted_media_url` — never a request to anywhere else.

    ⚠️ EVERY HOP GOES THROUGH HERE, not just the one Graph handed us. The
    bearer token is sent to whatever this returns, so a host that has not been
    checked must never be reachable with it.
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not any(host.endswith(suffix) for suffix in _MEDIA_HOSTS)
    ):
        # The HOST, never the URL: a media URL carries an access token in its
        # query string on some Meta paths.
        log.warning("refusing media host %r — not a Meta media host", host)
        raise VoiceError("untrusted_media_url")
    return url


async def download(account, media_id: str, client: httpx.AsyncClient) -> bytes:
    # Never fetch a URL supplied in the webhook or by a diner.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", media_id):
        raise VoiceError("invalid_media_id")
    credentials = _credentials(account)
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
        url = _trusted(str(info.get("url", "")))
    else:
        if not settings.voice_gupshup_enabled:
            raise VoiceError("provider_not_enabled")
        app_id = account.provider_app_id or ""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", app_id):
            raise VoiceError("invalid_app_id")
        url = f"https://partner.gupshup.io/partner/app/{app_id}/media/{media_id}/"
        headers = {"token": credentials["app_token"]}

    meta = account.provider is ChannelProvider.meta_cloud
    chunks, size = [], 0
    # ⚠️ **A 3xx IS NOT AN OUTAGE, AND IT USED TO BE TREATED AS ONE.** With
    # `follow_redirects=False` and no handling, `_check` turns any redirect
    # into `provider_unavailable` with `retryable=False` — which reaches the
    # diner as "I couldn't process that voice note", deterministically, for
    # every note. A media CDN is entitled to redirect, and §125 ran this whole
    # path exactly once with THE MEDIA DOWNLOAD STUBBED, so no test and no live
    # call has ever put a real Meta media URL through these lines.
    #
    # ⚠️ FOLLOWED BY HAND RATHER THAN BY `follow_redirects=True`, BECAUSE THE
    # ALLOW-LIST IS THE WHOLE GUARD. httpx would carry the Authorization header
    # to wherever the response pointed, and the host check above would become
    # decoration — the diner-supplied-media-id-to-arbitrary-request hole this
    # function exists to close. Every hop is re-validated against the SAME
    # allow-list BEFORE the bearer token is sent to it, so the token can only
    # ever reach a Meta host.
    #
    # ⚠️ AND THE LIST IS NOT WIDENED HERE. If a hop lands somewhere not on it,
    # that is `untrusted_media_url` with the host LOGGED — diagnosable, rather
    # than a guess about which CDN Meta is using this week. §222 widened an
    # allow-list on exactly this kind of hunch.
    for _ in range(_MAX_HOPS):
        async with client.stream(
            "GET", url, headers=headers, follow_redirects=False
        ) as response:
            if meta and response.is_redirect:
                target = str(response.headers.get("location", ""))
                if not target:
                    raise VoiceError("provider_unavailable", retryable=True)
                url = _trusted(urljoin(url, target))
                continue
            _check(response)
            for_size = response.headers.get("content-length")
            if for_size and int(for_size) > settings.voice_max_bytes:
                raise VoiceError("too_large")
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > settings.voice_max_bytes:
                    raise VoiceError("too_large")
                chunks.append(chunk)
            break
    else:
        raise VoiceError("too_many_redirects")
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


#: The other setting to try when the first comes back unsure.
#:
#: ⚠️ **DEEPGRAM'S LANGUAGE COVERAGE DOES NOT OVERLAP, AND THAT IS THE WHOLE
#: REASON THIS EXISTS.** Verified against their documentation, not assumed:
#: `multi` carries English, Spanish, French, German, HINDI, Russian,
#: Portuguese, Japanese, Italian and Dutch — and NOT Telugu. `te` carries
#: Telugu and nothing else. `detect_language` lists 35 languages and Telugu is
#: not among them, so auto-detection cannot close the gap either.
#:
#: One request therefore cannot serve a kitchen whose diners speak both. Until
#: 2026-09-14 production sent `multi` unconditionally, which meant every Telugu
#: voice note failed the confidence gate and came back `unclear_audio` — which
#: reads as "the bot cannot hear me" rather than as an unsupported language,
#: and is why it went unnoticed.
_FALLBACK = {"multi": "te", "te": "multi"}


def _params(language: str, keyterms: list[str]) -> list[tuple[str, str]]:
    params = [("model", "nova-3"), ("language", language), ("smart_format", "true")]
    # A conservative byte budget stays below Deepgram's 500-token cap,
    # including non-ASCII dish names. Never include diner/address data.
    budget = 400
    for term in keyterms[:30]:
        cost = len(term.encode("utf-8"))
        if not term or cost > budget:
            continue
        params.append(("keyterm", term))
        budget -= cost
    return params


#: The fewest words a second of speech may plausibly produce.
#:
#: ⚠️ **CONFIDENCE ALONE DOES NOT DETECT THE WRONG LANGUAGE, WHICH IS THE WHOLE
#: REASON THIS EXISTS.** Measured against the live API on 2026-09-14: 4.4
#: seconds of Hindi — "दो बटर नान और एक पनीर टिक्का, बस इतना ही, ऑर्डर कर दीजिए" —
#: sent with `language=te` came back as the single word "నాన్" at confidence
#: **0.85**, comfortably above `VOICE_MIN_CONFIDENCE`. Deepgram is confident
#: about the little it heard, not about having heard the sentence.
#:
#: So a wrong-language attempt passes the confidence gate and would be accepted
#: as the diner's order. Ten words become one. 0.33 words/second is far below
#: any real speech — conversational Hindi and Telugu both run 2-3 — so this
#: refuses the pathological case without touching an ordinary one.
_MIN_WORDS_PER_SECOND = 0.33


class _Heard(NamedTuple):
    text: str
    confidence: float
    #: Whether the transcript is long enough to be this much audio at all.
    plausible: bool


async def _listen(
    client, data: bytes, language: str, keyterms: list[str], seconds: float
) -> _Heard | None:
    """One billable request. What was heard, or None when it was not confident.

    ⚠️ RETURNS None RATHER THAN RAISING `unclear_audio`, because an unsure
    answer in one language is exactly the signal to try the other — and a raise
    here would end the attempt instead of advancing it. Only `transcribe`
    decides that both languages have been tried and the note is unusable.
    """
    response = await client.post(
        "https://api.deepgram.com/v1/listen", params=_params(language, keyterms),
        content=data,
        headers={"Authorization": f"Token {settings.deepgram_api_key}",
                 "Content-Type": "application/octet-stream"},
    )
    _check(response)
    result = response.json()
    alternative = result["results"]["channels"][0]["alternatives"][0]
    text = str(alternative.get("transcript", "")).strip()
    confidence = float(alternative.get("confidence", 0))
    if not text or not math.isfinite(confidence) or confidence < settings.voice_min_confidence:
        return None
    if len(text) > 4000:
        raise VoiceError("transcript_too_long")
    return _Heard(text, confidence, len(text.split()) >= seconds * _MIN_WORDS_PER_SECOND)


async def transcribe(
    account, media_id: str, keyterms: list[str], *, language: str | None = None
) -> Transcript:
    """The words in a voice note, in whichever of the two languages it was.

    `language` is this restaurant's usual one — `Restaurant.voice_language`, or
    the deployment default when it has none. It decides which request is made
    FIRST, not which languages are understood: a note that comes back unsure is
    retried with the other setting, so Telugu and Hindi both work at every
    restaurant regardless of what is configured.

    ⚠️ **DOWNLOADED ONCE, LISTENED TO AT MOST TWICE.** The media is fetched
    before the loop because Meta's media URLs are short-lived and single-use in
    practice; re-fetching per attempt would make the fallback fail for a reason
    that has nothing to do with language.
    """
    if not settings.deepgram_api_key:
        raise VoiceError("not_configured")
    primary = language or settings.deepgram_language
    try:
        async with asyncio.timeout(50), httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            data = await download(account, media_id, client)
            seconds = validate_audio(data)
            # ⚠️ THE FIRST *PLAUSIBLE* ANSWER, NOT THE FIRST CONFIDENT ONE.
            # A wrong-language pass is confident about the one word it caught.
            best: _Heard | None = None
            for attempt in (primary, _FALLBACK.get(primary)):
                if attempt is None:
                    continue
                heard = await _listen(client, data, attempt, keyterms, seconds)
                if heard is None:
                    continue
                if heard.plausible:
                    return Transcript(heard.text, seconds)
                # ⚠️ KEPT, NOT DISCARDED. A genuine one-word note — "yes", or
                # "ఆ" — is implausible by the words-per-second rule and still
                # the correct answer. Refusing every short utterance to catch
                # the wrong-language case would break confirmations, which are
                # exactly the short ones.
                if best is None or heard.confidence > best.confidence:
                    best = heard
            if best is not None:
                return Transcript(best.text, seconds)
            raise VoiceError("unclear_audio")
    except (httpx.HTTPError, TimeoutError) as exc:
        raise VoiceError("provider_unavailable", retryable=True) from exc
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise VoiceError("invalid_provider_response") from exc


#: What to say when a voice note cannot be used, in the language the kitchen's
#: diners actually speak.
#:
#: ⚠️ KEYED ON THE RESTAURANT'S SETTING, NOT ON A DETECTED LANGUAGE. By the time
#: this is reached there is no transcript to detect anything from — that is what
#: failed. `Restaurant.voice_language` is the only evidence available, and a
#: kitchen configured for Telugu asking "please repeat" in English is the exact
#: broken-product feeling `app/chat/language.py` was extracted to prevent.
#:
#: ⚠️ EVERY ONE ENDS BY SAYING NOTHING WAS ADDED. A diner who has just spoken
#: their order needs to know the cart is unchanged; silence on that point is
#: what makes someone re-send and order twice.
_REFUSALS = {
    "te": {
        "too_long": "దయచేసి చిన్న వాయిస్ నోట్ పంపండి ({seconds} సెకన్ల లోపు). ఏమీ జోడించలేదు.",
        "unclear_audio": "మీ ఆర్డర్ స్పష్టంగా వినిపించలేదు. దయచేసి మళ్లీ చెప్పండి లేదా టైప్ చేయండి. ఏమీ జోడించలేదు.",
        "default": "ఆ వాయిస్ నోట్‌ను ప్రాసెస్ చేయలేకపోయాను. దయచేసి మీ ఆర్డర్ టైప్ చేయండి. ఏమీ జోడించలేదు.",
    },
    "hi": {
        "too_long": "कृपया छोटा वॉइस नोट भेजें ({seconds} सेकंड से कम)। कुछ भी नहीं जोड़ा गया।",
        "unclear_audio": "मुझे आपका ऑर्डर साफ़ सुनाई नहीं दिया। कृपया दोबारा बोलें या टाइप करें। कुछ भी नहीं जोड़ा गया।",
        "default": "मैं वह वॉइस नोट प्रोसेस नहीं कर पाया। कृपया अपना ऑर्डर टाइप करें। कुछ भी नहीं जोड़ा गया।",
    },
    "en": {
        "too_long": "Please send a shorter voice note (under {seconds} seconds). Nothing was added.",
        "unclear_audio": "I couldn't hear the order clearly. Please repeat it or type the items. Nothing was added.",
        "default": "I couldn't process that voice note. Please type your order or use the menu. Nothing was added.",
    },
}


def refusal(reason: str, language: str | None = None) -> str:
    """Why the voice note could not be used, said in the diner's own language.

    `language` is `Restaurant.voice_language`.

    ⚠️ **RESOLVED THE SAME WAY `transcribe` RESOLVES IT, AND THAT COUPLING IS
    THE POINT.** NULL means "follow `DEEPGRAM_LANGUAGE`" for which language is
    heard, so it has to mean the same for which language is spoken back. Reading
    the column alone would make a deployment defaulted to `te` transcribe Telugu
    and then apologise in English — the exact split-brain `app/chat/language.py`
    was extracted to stop.

    `multi` means English: it spans ten languages and English is the only one of
    them this product is certain a diner shares.
    """
    wording = _REFUSALS.get(language or settings.deepgram_language, _REFUSALS["en"])
    key = "too_long" if reason in {"too_long", "too_large"} else reason
    template = wording.get(key) or wording["default"]
    return template.format(seconds=settings.voice_max_seconds)
