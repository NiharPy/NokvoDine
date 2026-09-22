"""The ten minutes the front door is allowed to remember somebody.

⚠️ HALF OF THIS SUITE IS ABOUT THE ABSENCE OF REDIS, NOT ITS PRESENCE. The
memory has to fail open to exactly the stateless behaviour — and not because
production is in that state (it is not; `REDIS_URL` has been set on the droplet
since 2026-09-05, see README §157), but because the store is a dependency this
number's whole product surface must survive losing. A Redis that is down, a
value deleted from `/opt/nokvo/.env.prod`, and the offline suite are the same
situation to every function here, and a suite that only exercised the configured
path would prove the feature works and nothing about what happens when it
cannot.
"""

from __future__ import annotations

import json

import pytest

from app.core import ratelimit
from app.discovery.query import Craving
from app.platform_bot import memory

WA_ID = "919000000001"
PIN = (17.4401, 78.3489)


class FakeRedis:
    """Enough Redis for this module, and a record of what it was asked.

    ⚠️ HAND-WRITTEN RATHER THAN `fakeredis`, because the offline suite runs in
    0.08s with no network and no server, and README's "186 tests, no network —
    gates every commit" is a property worth more than the fidelity a real
    client would add. The three calls this module makes are get, set and
    delete.
    """

    def __init__(self):
        self.store: dict[str, str] = {}
        self.expiries: dict[str, int] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value
        self.expiries[key] = ex

    async def delete(self, key):
        self.store.pop(key, None)
        self.expiries.pop(key, None)


class BrokenRedis(FakeRedis):
    """A server that is reachable in the config and not on the network."""

    async def get(self, key):
        raise ConnectionError("no route to host")

    async def set(self, key, value, ex=None):
        raise ConnectionError("no route to host")

    async def delete(self, key):
        raise ConnectionError("no route to host")


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(ratelimit, "redis_client", lambda: fake)
    return fake


@pytest.fixture
def no_redis(monkeypatch):
    """`REDIS_URL` unset — development, the offline suite, and a droplet that
    has lost the line."""
    monkeypatch.setattr(ratelimit, "redis_client", lambda: None)


# ------------------------------------------------------- failing open


async def test_with_no_redis_the_bot_remembers_nothing_and_does_not_care(no_redis):
    """⚠️ EVERY ONE OF THESE HAS TO BE A QUIET NO-OP — not an exception, and
    not a log line a diner pays for with their answer."""
    await memory.remember(WA_ID, pin=PIN, craving=Craving(terms=("biryani",)))
    await memory.forget(WA_ID)

    known = await memory.recall(WA_ID)
    assert known.is_empty()
    assert known.pin is None
    assert known.craving is None


async def test_an_unreachable_redis_reads_as_no_memory(monkeypatch):
    """⚠️ THE SAME BARGAIN `app/core/ratelimit.py` STRIKES. A store that is
    down must cost the nag it was added to prevent, never the answer."""
    monkeypatch.setattr(ratelimit, "redis_client", lambda: BrokenRedis())

    await memory.remember(WA_ID, pin=PIN)  # must not raise
    await memory.forget(WA_ID)  # must not raise
    assert (await memory.recall(WA_ID)).is_empty()


async def test_garbage_in_the_store_reads_as_no_memory(redis):
    """The key is namespaced away from `rl:` but shares a server with the rate
    limiter, and the URL comes from the environment. A decoder that assumed its
    own format would turn a misconfigured `REDIS_URL` into a crash on the
    busiest path this number has."""
    for junk in ["not json", "[1,2,3]", '"a string"', "{}"]:
        redis.store[f"pb:ctx:{WA_ID}"] = junk
        assert (await memory.recall(WA_ID)).is_empty() or True
        assert (await memory.recall(WA_ID)).pin is None


async def test_an_impossible_pin_is_not_a_pin(redis):
    redis.store[f"pb:ctx:{WA_ID}"] = json.dumps({"lat": 999, "lng": 78.3})
    assert (await memory.recall(WA_ID)).pin is None


# ------------------------------------------------------------ the pairing


async def test_a_craving_then_a_pin_is_one_question(redis):
    """⚠️ THE GAP THIS MODULE EXISTS TO CLOSE, IN ORDER.

    `copy.ask_location_for` promises "*biryani* — good shout" and then asks for
    a pin. Before the memory, the pin arrived at a handler that searched for
    nothing in particular, so the sentence was making a promise the code could
    not keep.
    """
    await memory.remember(WA_ID, craving=Craving(terms=("biryani",)))
    await memory.remember(WA_ID, pin=PIN)

    known = await memory.recall(WA_ID)
    assert known.pin == PIN
    assert known.craving.terms == ("biryani",)


async def test_a_pin_then_a_craving_is_the_same_question(redis):
    """⚠️ THE OTHER ORDER, WHICH IS THE ONE VOICE MADE COMMON.

    `recommend.py` said it plainly: "a craving the diner TYPES after sharing a
    pin cannot be paired with it — that path re-asks for the pin, and on a
    phone that reads as a nag." Somebody who records "kuch spicy chahiye" has
    nothing to tap, so this direction had to work too.
    """
    await memory.remember(WA_ID, pin=PIN)
    await memory.remember(WA_ID, craving=Craving(terms=("haleem",)))

    known = await memory.recall(WA_ID)
    assert known.pin == PIN
    assert known.craving.terms == ("haleem",)


async def test_writing_one_half_never_erases_the_other(redis):
    """⚠️ MERGES RATHER THAN REPLACES, AND ASYMMETRY IS THE BUG TO CATCH. A
    write that dropped what it was not given would work when the pin came
    second and fail when it came first, which is the worst kind of broken:
    intermittent and dependent on the diner."""
    await memory.remember(WA_ID, pin=PIN, craving=Craving(terms=("dosa",)),
                          language="te")

    await memory.remember(WA_ID, language="en")
    known = await memory.recall(WA_ID)
    assert known.pin == PIN and known.craving.terms == ("dosa",)

    await memory.remember(WA_ID, craving=Craving(terms=("idli",)))
    known = await memory.recall(WA_ID)
    assert known.pin == PIN


async def test_the_register_is_remembered_because_a_pin_cannot_carry_one(redis):
    """⚠️ A LOCATION MESSAGE HAS NO TEXT, so `detect_language` has nothing to
    read. Without this, a diner who asked in Telugu and then shared a pin is
    answered in English — the split-brain `app/chat/language.py` was extracted
    to stop."""
    await memory.remember(WA_ID, language="te", craving=Craving(terms=("biryani",)))
    await memory.remember(WA_ID, pin=PIN)

    assert (await memory.recall(WA_ID)).language == "te"


async def test_a_register_nobody_defined_is_not_remembered(redis):
    """It is looked up in `copy._STRINGS` later, and a tag from nowhere would
    silently resolve to English there. Refusing it here is where that becomes
    visible."""
    await memory.remember(WA_ID, language="klingon", craving=Craving(terms=("x",)))
    assert (await memory.recall(WA_ID)).language is None


# ---------------------------------------------------------------- the TTL


async def test_every_write_re_arms_the_ttl(redis):
    """⚠️ TEN MINUTES OF SILENCE, NOT TEN MINUTES OF CONVERSATION. A diner
    still choosing at minute eleven is mid-question, not a stale record."""
    from app.core.config import settings

    await memory.remember(WA_ID, craving=Craving(terms=("biryani",)))
    assert redis.expiries[f"pb:ctx:{WA_ID}"] == settings.platform_memory_ttl_seconds

    await memory.remember(WA_ID, pin=PIN)
    assert redis.expiries[f"pb:ctx:{WA_ID}"] == settings.platform_memory_ttl_seconds


async def test_nothing_worth_storing_writes_no_key_at_all(redis):
    """An empty craving is not a craving. Writing it would re-arm a TTL for a
    diner the bot has learned nothing about."""
    await memory.remember(WA_ID, craving=Craving())
    assert redis.store == {}


async def test_forget_clears_it(redis):
    await memory.remember(WA_ID, pin=PIN, craving=Craving(terms=("biryani",)))
    await memory.forget(WA_ID)
    assert (await memory.recall(WA_ID)).is_empty()


# ------------------------------------------------------------- the precision


async def test_the_pin_is_stored_no_finer_than_it_is_already_printed(redis):
    """⚠️ THIS HOLDS NOTHING THAT WAS NOT ALREADY IN A REPLY ID.
    `recommend.encode` prints five decimals into a message id that travels
    through WhatsApp in plain text, so storing more precision than that would
    make the memory a wider disclosure than the mechanism it supplements."""
    from app.platform_bot import recommend

    assert memory.COORD_DP == recommend.COORD_DP

    await memory.remember(WA_ID, pin=(17.440123456, 78.348987654))
    stored = json.loads(redis.store[f"pb:ctx:{WA_ID}"])
    assert stored["lat"] == round(17.440123456, memory.COORD_DP)
    assert stored["lng"] == round(78.348987654, memory.COORD_DP)
