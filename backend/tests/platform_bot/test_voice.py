"""Voice notes on NOKVO's own number.

⚠️ THIS PATH DID NOT EXIST, AND ITS ABSENCE WAS SILENT. `app/messaging/inbox.py`
gated transcription on `restaurant_id is not None`, and the platform number
resolves to no tenant by definition — so an audio message skipped Deepgram
entirely, reached `platform_bot.words_of` as a message carrying no text, and was
answered with the greeting. A diner who spoke their craving was asked "what are
you hungry for?", which is the worst available reply to somebody who has just
said it.

The interesting assertions here are about the seam rather than the vendor: the
platform number has no `whatsapp_accounts` row, so the question is whether the
media download can find credentials without one — and whether it still refuses
every URL it refused before.
"""

from __future__ import annotations

import io
import wave
from types import SimpleNamespace

import httpx
import pytest

from app.chat import voice
from app.core import crypto
from app.core.config import settings
from app.models.whatsapp import ChannelProvider
from app.platform_bot import copy, understand

TOKEN = "platform-token"
PNID = "1288601484342062"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "platform_access_token", TOKEN)
    monkeypatch.setattr(settings, "platform_phone_number_id", PNID)
    monkeypatch.setattr(settings, "deepgram_api_key", "test-deepgram")
    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def recording(seconds=1.0):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0\0" * int(8000 * seconds))
    return buffer.getvalue()


# ------------------------------------------------------------- the sender


def test_an_unconfigured_platform_number_has_no_sender(monkeypatch):
    """⚠️ None RATHER THAN A RAISE, for the reason `registry.platform_channel`
    gives: the caller has something specific to log — a diner sent a voice note
    to NOKVO's own number and nothing could fetch it — and that is worth
    telling apart from a transcription failure."""
    monkeypatch.setattr(settings, "platform_access_token", "")
    monkeypatch.setattr(settings, "platform_phone_number_id", "")
    assert voice.platform_sender() is None

    monkeypatch.setattr(settings, "platform_phone_number_id", PNID)
    assert voice.platform_sender() is None, "half-configured is unconfigured"


def test_the_sender_carries_the_environment_credentials(configured):
    sender = voice.platform_sender()
    assert sender.phone_number_id == PNID
    assert sender.credentials == {"access_token": TOKEN}
    assert sender.provider is ChannelProvider.meta_cloud


def test_plaintext_credentials_need_no_key_and_no_row(configured):
    """⚠️ ENCRYPTING A SECRET SO THE NEXT LINE CAN DECRYPT IT PROTECTS NOTHING.
    `credentials_encrypted` protects a secret at rest in Postgres. The platform
    token is already in the process environment, and a round trip through
    Fernet would only add a key that can be wrong."""
    assert voice._credentials(voice.platform_sender()) == {"access_token": TOKEN}


def test_an_account_row_still_gets_decrypted(configured):
    """The seam must not have quietly changed the tenant path underneath it."""
    account = SimpleNamespace(
        provider=ChannelProvider.meta_cloud,
        phone_number_id="phone",
        credentials_encrypted=crypto.encrypt_json({"access_token": "tenant-token"}),
    )
    assert voice._credentials(account) == {"access_token": "tenant-token"}


# -------------------------------------------------------------- the guards


@pytest.mark.parametrize(
    "url",
    [
        "http://lookaside.fbsbx.com/a",
        "https://127.0.0.1/a",
        "https://fbsbx.com.evil.test/a",
        "https://lookaside.fbsbx.com:8080/a",
    ],
)
async def test_the_platform_number_refuses_the_same_urls_a_tenant_does(
    url, configured
):
    """⚠️ THE POINT OF ROUTING BOTH THROUGH ONE `download`. A second download
    function for the platform number is how these guards drift apart, and they
    are the guards that keep a diner-supplied media id from becoming a request
    to an address of the sender's choosing."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"url": url})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(voice.VoiceError, match="untrusted_media_url"):
            await voice.download(voice.platform_sender(), "123", client)


async def test_a_media_id_that_is_not_an_id_is_never_fetched(configured):
    """Checked before the first request, so a crafted id cannot reach the
    network at all."""
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: pytest.fail("nothing should have been fetched")
        )
    ) as client:
        for bad in ["../../etc/passwd", "a/b", "", "x" * 300]:
            with pytest.raises(voice.VoiceError, match="invalid_media_id"):
                await voice.download(voice.platform_sender(), bad, client)


# ----------------------------------------------------------- transcription


async def test_a_voice_note_on_the_platform_number_is_transcribed(
    configured, monkeypatch
):
    """End to end through the real `transcribe`, with the platform sender in
    place of a tenant row."""
    audio = recording()
    seen = {}

    def transport(request):
        if request.url.host == "graph.facebook.com":
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            assert request.url.params["phone_number_id"] == PNID
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/media",
                    "file_size": len(audio),
                },
            )
        if request.url.host == "lookaside.fbsbx.com":
            return httpx.Response(200, content=audio)
        assert request.url.host == "api.deepgram.com"
        seen["language"] = request.url.params["language"]
        seen["keyterms"] = request.url.params.get_list("keyterm")
        return httpx.Response(
            200,
            json={
                "results": {
                    "channels": [
                        {
                            "alternatives": [
                                {"transcript": "biryani kavali", "confidence": 0.97}
                            ]
                        }
                    ]
                }
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        voice.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(transport), **kwargs),
    )

    transcript = await voice.transcribe(
        voice.platform_sender(), "123", understand.VOICE_KEYTERMS, language=None
    )

    assert transcript.text == "biryani kavali"
    assert transcript.seconds == 1.0
    # ⚠️ NULL LANGUAGE FOLLOWS `DEEPGRAM_LANGUAGE`, exactly as it does for a
    # restaurant with no `voice_language` set. There is no column to read here,
    # and `transcribe` still retries with the other setting when the first is
    # unsure — which is what makes Telugu and Hindi both work on this number.
    assert seen["language"] == settings.deepgram_language
    assert "biryani" in seen["keyterms"]


def test_the_keyterms_fit_deepgrams_budget():
    """⚠️ `voice._params` SPENDS A 400-BYTE BUDGET IN ORDER AND SILENTLY STOPS,
    so a list that overruns it loses its tail without an error. The entries are
    ordered by how badly the hint is needed; this asserts the ones that matter
    most are the ones that survive."""
    params = voice._params("multi", understand.VOICE_KEYTERMS)
    kept = [value for key, value in params if key == "keyterm"]

    assert kept, "the budget refused everything"
    assert kept[0] == "biryani"
    for word in ("haleem", "pesarattu", "gongura"):
        assert word in kept, f"{word} is exactly the word Nova-3 needs help with"


# ------------------------------------------------------------- the refusal


@pytest.mark.parametrize("register", ["en", "hi", "te", "hi-en", "te-en"])
def test_a_failed_note_is_apologised_for_in_the_diners_register(register):
    refusal = copy.voice_refusal("unclear_audio", 120, register)
    assert refusal
    assert refusal == copy._STRINGS[register]["voice_unclear"]


def test_the_front_doors_refusal_never_mentions_a_cart():
    """⚠️ DELIBERATELY DIFFERENT FROM `app/chat/voice.py:refusal`, WHICH ENDS
    EVERY SENTENCE WITH "nothing was added".

    That wording exists because on a restaurant's number a voice note is an
    ORDER, and a diner who has just spoken one needs to know the cart is
    unchanged — silence on that point is what makes someone send it twice and
    order twice. This number has no cart, so the same sentence would be
    reassuring somebody about a thing that was never at risk, and the useful
    thing to say instead is what to do next.
    """
    from app.chat.voice import refusal as tenant_refusal

    assert "nothing was added" in tenant_refusal("unclear_audio", "en").lower()

    for register in ("en", "hi", "te", "hi-en", "te-en"):
        front_door = copy.voice_refusal("unclear_audio", 120, register)
        assert "added" not in front_door.lower()
        assert "जोड़ा" not in front_door
        assert "జోడించ" not in front_door


def test_a_long_note_is_told_the_limit_it_broke():
    body = copy.voice_refusal("too_long", 120, "en")
    assert "120" in body

    # `too_large` is a byte ceiling rather than a duration one, and a diner
    # cannot act on "too many bytes" — being told the seconds is the actionable
    # half of the same refusal.
    assert copy.voice_refusal("too_large", 120, "en") == body


def test_an_unknown_reason_still_says_something_useful():
    """Deepgram can fail in ways this product has not seen. A `KeyError` on the
    reason would turn a transcription failure into no reply at all."""
    body = copy.voice_refusal("something_new_from_the_vendor", 120, "te")
    assert body == copy._STRINGS["te"]["voice_unavailable"]
