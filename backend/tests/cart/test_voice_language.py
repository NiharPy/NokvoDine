"""Telugu and Hindi voice notes must work the same, and no one request does both.

⚠️ THE CONSTRAINT IS DEEPGRAM'S, AND IT IS WHY THIS FILE EXISTS. Verified
against their documentation rather than assumed:

    language=multi        English, Spanish, French, German, HINDI, Russian,
                          Portuguese, Japanese, Italian, Dutch — no Telugu
    language=te           Telugu, and nothing else
    detect_language=true  35 languages, Telugu not among them

Production sent `multi` unconditionally until 2026-09-14, so Hindi worked and
every Telugu note failed the confidence gate as `unclear_audio` — indis-
tinguishable, to a diner, from the bot simply not hearing them.
"""

import io
import wave
from types import SimpleNamespace

import httpx
import pytest

from app.chat import voice
from app.core import crypto
from app.core.config import settings
from app.models.whatsapp import ChannelProvider

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    monkeypatch.setattr(settings, "deepgram_api_key", "test-deepgram")
    monkeypatch.setattr(settings, "deepgram_language", "multi")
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


def account():
    return SimpleNamespace(
        provider=ChannelProvider.meta_cloud, phone_number_id="phone",
        credentials_encrypted=crypto.encrypt_json({"access_token": "meta-token"}),
    )


def deepgram(monkeypatch, answers, seconds=1):
    """Mount a transport that answers each Deepgram call from `answers` in turn.

    `answers` holds (transcript, confidence) pairs. Records every language asked
    for, and how many times the audio itself was fetched.
    """
    audio = recording(seconds)
    asked: list[str] = []
    downloads: list[str] = []

    def transport(request):
        host = request.url.host
        if host == "graph.facebook.com":
            return httpx.Response(200, json={
                "url": "https://lookaside.fbsbx.com/media", "file_size": len(audio)})
        if host == "lookaside.fbsbx.com":
            downloads.append(str(request.url))
            return httpx.Response(200, content=audio)
        assert host == "api.deepgram.com"
        asked.append(request.url.params["language"])
        transcript, confidence = answers[len(asked) - 1]
        return httpx.Response(200, json={"results": {"channels": [{"alternatives": [
            {"transcript": transcript, "confidence": confidence}
        ]}]}})

    original = httpx.AsyncClient
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kw: original(
        transport=httpx.MockTransport(transport), **kw))
    return asked, downloads


# ------------------------------------------------------------ which one first


async def test_a_telugu_kitchen_is_asked_for_telugu_first(monkeypatch):
    asked, _ = deepgram(monkeypatch, [("రెండు బటర్ నాన్", 0.95)])
    result = await voice.transcribe(account(), "123", [], language="te")
    assert result.text == "రెండు బటర్ నాన్"
    # One request, because the kitchen's usual language was tried first.
    assert asked == ["te"]


async def test_an_unset_language_follows_the_deployment_default(monkeypatch):
    asked, _ = deepgram(monkeypatch, [("two butter naan", 0.95)])
    await voice.transcribe(account(), "123", [], language=None)
    assert asked == ["multi"]


# ------------------------------------------------------------- the fallback


async def test_a_hindi_note_at_a_telugu_kitchen_still_works(monkeypatch):
    """⚠️ THE POINT OF THE WHOLE CHANGE. `te` cannot hear Hindi; `multi` can."""
    asked, _ = deepgram(monkeypatch, [("", 0.10), ("दो बटर नान", 0.96)])
    result = await voice.transcribe(account(), "123", [], language="te")
    assert result.text == "दो बटर नान"
    assert asked == ["te", "multi"]


async def test_a_telugu_note_at_a_hindi_kitchen_still_works(monkeypatch):
    asked, _ = deepgram(monkeypatch, [("", 0.10), ("రెండు బటర్ నాన్", 0.96)])
    result = await voice.transcribe(account(), "123", [], language="multi")
    assert result.text == "రెండు బటర్ నాన్"
    assert asked == ["multi", "te"]


async def test_the_audio_is_fetched_once_across_both_attempts(monkeypatch):
    """⚠️ META'S MEDIA URLS ARE SHORT-LIVED. A re-fetch would fail the retry
    for a reason that has nothing to do with language."""
    asked, downloads = deepgram(monkeypatch, [("", 0.10), ("दो बटर नान", 0.96)])
    await voice.transcribe(account(), "123", [], language="te")
    assert len(asked) == 2
    assert len(downloads) == 1


async def test_a_confident_first_pass_costs_only_one_request(monkeypatch):
    """Deepgram bills by the minute — the fallback must not be routine."""
    asked, _ = deepgram(monkeypatch, [("two butter naan", 0.95), ("never", 0.99)])
    await voice.transcribe(account(), "123", [], language="multi")
    assert asked == ["multi"]


async def test_both_languages_unsure_is_a_refusal(monkeypatch):
    asked, _ = deepgram(monkeypatch, [("", 0.1), ("", 0.1)])
    with pytest.raises(voice.VoiceError) as raised:
        await voice.transcribe(account(), "123", [], language="te")
    assert raised.value.reason == "unclear_audio"
    assert asked == ["te", "multi"]


# --------------------------------------------------------- what they are told


def test_a_telugu_kitchen_asks_for_a_repeat_in_telugu():
    said = voice.refusal("unclear_audio", "te")
    assert any("ఀ" <= ch <= "౿" for ch in said), said
    assert "couldn't hear" not in said


def test_a_hindi_kitchen_asks_for_a_repeat_in_hindi():
    said = voice.refusal("unclear_audio", "hi")
    assert any("ऀ" <= ch <= "ॿ" for ch in said)


@pytest.mark.parametrize("language", ["multi", None, "fr"])
def test_everything_else_is_answered_in_english(language):
    assert "couldn't hear" in voice.refusal("unclear_audio", language)


def test_an_unset_column_is_refused_in_the_deployment_default(monkeypatch):
    """⚠️ NULL MEANS THE SAME THING ON BOTH SIDES. A deployment defaulted to
    Telugu that transcribes Telugu and apologises in English is split-brained."""
    monkeypatch.setattr(settings, "deepgram_language", "te")
    assert any("ఀ" <= ch <= "౿" for ch in voice.refusal("unclear_audio", None))


def test_every_refusal_says_the_cart_is_untouched():
    """A diner who is not told costs the kitchen a duplicate order."""
    for language, marker in [("en", "Nothing was added"), ("te", "జోడించలేదు"),
                             ("hi", "नहीं जोड़ा गया")]:
        for reason in ["unclear_audio", "too_long", "not_configured"]:
            assert marker in voice.refusal(reason, language)


# ------------------------------------------- confidence is not enough on its own


async def test_a_confident_wrong_language_pass_is_not_accepted(monkeypatch):
    """⚠️ THE REAL NUMBERS, MEASURED AGAINST THE LIVE API ON 2026-09-14.

    4.4s of Hindi sent with `language=te` came back as the single word "నాన్"
    at confidence **0.85** — above `VOICE_MIN_CONFIDENCE`. Deepgram was
    confident about the little it heard, not about having heard the sentence.
    Triggering the fallback on confidence alone would have accepted it, and a
    ten-word order would have become one word.
    """
    asked, _ = deepgram(monkeypatch, [
        ("నాన్", 0.85),
        ("दो butter नान और एक पनीर टिक्का. बस इतना ही, order कर दीजिए.", 0.99),
    ], seconds=4.4)
    result = await voice.transcribe(account(), "123", [], language="te")
    assert result.text.startswith("दो butter")
    assert asked == ["te", "multi"]


async def test_a_genuinely_short_note_is_still_accepted(monkeypatch):
    """⚠️ CONFIRMATIONS ARE THE SHORT ONES, so brevity cannot simply refuse.

    "ఆ" over four seconds is implausible by words-per-second and is exactly
    what a diner saying yes sounds like. Both passes look thin; the more
    confident one is still the answer.
    """
    asked, _ = deepgram(monkeypatch, [("ఆ", 0.93), ("aa", 0.80)], seconds=4.0)
    result = await voice.transcribe(account(), "123", [], language="te")
    assert result.text == "ఆ"
    # Both were tried before settling, because neither looked like enough.
    assert asked == ["te", "multi"]


async def test_a_plausible_first_pass_short_circuits(monkeypatch):
    """A full sentence in the kitchen's own language costs exactly one call."""
    asked, _ = deepgram(monkeypatch, [
        ("రెండు బటర్ నాన్ మరియు ఒక పనీర్ టిక్కా అంతే", 0.95), ("never", 0.99),
    ], seconds=4.4)
    result = await voice.transcribe(account(), "123", [], language="te")
    assert result.text.startswith("రెండు")
    assert asked == ["te"]
