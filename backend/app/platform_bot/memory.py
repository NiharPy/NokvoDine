"""What the front door may remember about a diner, and for how long.

⚠️ THIS IS THE FIRST THING THIS NUMBER HAS EVER REMEMBERED ABOUT ANYONE.
README §65's claim that the platform bot "writes nothing at all" stops being
literally true here, so the reversal is recorded rather than quietly made.

WHY IT WAS UNAVOIDABLE. A recommendation needs two facts — where the diner is
and what they want — and WhatsApp delivers them in separate messages: text
carries no location and a pin carries no text. `recommend.py` solved half of
that by printing the pin into the reply ids of the follow-up list, so tapping a
row is a complete request. It also said plainly what the trick left broken:

    "A craving the diner TYPES after sharing a pin cannot be paired with it —
     that path re-asks for the pin, and on a phone that reads as a nag."

Voice notes made the broken half the common one. Someone who records "kuch
spicy chahiye, paas mein" has typed nothing to tap, and being asked to share a
pin and then say the whole thing again is precisely the broken-product feeling
this change set out to remove. The same gap swallowed the craving the greeting
had just echoed back: before this, `ask_location_for` promised "*biryani* —
good shout", and the pin that followed arrived at a handler that searched for
nothing in particular.

WHAT MAKES IT DEFENSIBLE IS A MECHANISM, NOT A POLICY.

    * Redis, never Postgres. No table, no migration, no row for an operator to
      browse and no backup that carries it.
    * The container runs `--save "" --appendonly no`, so nothing reaches disk.
      A restart forgets every diner by construction rather than by promise.
    * One key per diner with a TTL Redis enforces itself. Nothing sweeps this,
      so there is no loop whose death silently turns a ten-minute memory into a
      permanent one.
    * Coordinates at the precision `recommend.encode` already prints into reply
      ids, so this holds nothing that was not already travelling through
      WhatsApp in plain text.

⚠️ AND IT FAILS OPEN TO STATELESSNESS. With `REDIS_URL` unset every function
here returns None and the bot behaves precisely as the version before it did —
the reply-id path still works and a typed craving after a pin still re-asks.
Turning the memory off is deleting one line from `/opt/nokvo/.env.prod`, not a
code change, which is the property worth having on the first thing a product
remembers about its users.

⚠️ AND `REDIS_URL` IS ALREADY SET IN PRODUCTION, WHICH IS NOT WHAT THE REPOSITORY
LOOKS LIKE. It appears in no template committed before 2026-09-22, in no
`infra/secrets.map` entry and in no workflow — so reading the repository alone
gives the confident and wrong answer that the rate limiters have been running
per-worker all along. The evidence it is set: the vault holds a `redis-url`
secret created 2026-09-05, UNTAGGED, and `scripts/pull-secrets.py:set_secret`
writes no tags while only ever seeding a secret whose variable is already in the
droplet's file. An untagged secret is therefore proof of a line in
`/opt/nokvo/.env.prod` rather than evidence of an orphan.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.core import ratelimit
from app.core.config import settings
from app.discovery.query import Craving

# ⚠️ `ratelimit.redis_client()` THROUGH THE MODULE, NEVER `from ... import
# redis_client`. A bound name is a second reference to the same connection that
# no test seam can reach — `ratelimit.reset_redis_client` exists precisely so
# the client can be swapped, and importing the function by name would make this
# module the one place that swap does not apply. It is also what lets the
# offline suite exercise the memory with no server; see
# `tests/platform_bot/test_memory.py`.

log = logging.getLogger("nokvo.platform_bot.memory")

#: Namespaced away from `rl:` — `app/core/ratelimit.py` owns that prefix on the
#: same server, and one shared keyspace would make an eviction policy tuned for
#: rate-limit counters silently apply to this.
_PREFIX = "pb:ctx"

#: The same five decimals `recommend.COORD_DP` prints into a reply id. Stated
#: here rather than imported to avoid a cycle, and asserted equal by
#: `tests/platform_bot/test_memory.py` so the two cannot drift.
COORD_DP = 5


def _key(wa_id: str) -> str:
    return f"{_PREFIX}:{wa_id}"


def _craving_to_json(craving: Craving | None) -> dict | None:
    if craving is None or craving.is_empty():
        return None
    return {
        "terms": list(craving.terms),
        "veg": craving.veg,
        "max_price_paise": craving.max_price_paise,
        "spice": craving.spice,
    }


def _craving_from_json(raw: object) -> Craving | None:
    """Rebuild a craving, or None if this is not one.

    ⚠️ VALIDATED RATHER THAN TRUSTED, even though we wrote it. The value comes
    back from a server shared with the rate limiter and reached by a URL from
    the environment; a decoder that assumed its own format would turn a
    misconfigured `REDIS_URL` into a crash on the busiest path this number has.
    """
    if not isinstance(raw, dict):
        return None
    terms = raw.get("terms")
    if not isinstance(terms, list):
        terms = []
    veg = raw.get("veg")
    price = raw.get("max_price_paise")
    spice = raw.get("spice")
    craving = Craving(
        terms=tuple(str(term) for term in terms if isinstance(term, str))[:4],
        veg=veg if isinstance(veg, bool) else None,
        max_price_paise=price if isinstance(price, int) and price > 0 else None,
        spice=spice if spice in {"hot", "mild"} else None,
    )
    return None if craving.is_empty() else craving


#: The registers `app/router/normalize.py:detect_language` can return, so a
#: value that came back from Redis can be validated against the same set
#: `app/platform_bot/copy.py` looks up.
_REGISTERS = frozenset({"en", "hi", "te", "hi-en", "te-en", "mx", "mixed", "und"})


@dataclass(frozen=True, slots=True)
class Context:
    """What the front door is holding for one diner, mid-question.

    A record rather than a tuple because it grew a third field the day voice
    landed, and a caller unpacking three positional values is a caller that
    breaks silently when a fourth arrives.
    """

    pin: tuple[float, float] | None = None
    craving: Craving | None = None
    #: ⚠️ THE REGISTER IS REMEMBERED BECAUSE A PIN CANNOT CARRY ONE. A location
    #: message has no text, so `detect_language` has nothing to read, and a
    #: diner who asked in Telugu and then shared a pin would be answered in
    #: English — the split-brain `app/chat/language.py` was extracted to stop.
    #: A failed voice note is the other case: there is no transcript to detect
    #: anything from, which is exactly why `app/chat/voice.py:refusal` keys on
    #: a restaurant column. This number has no column, so it has this.
    language: str | None = None

    def is_empty(self) -> bool:
        return self.pin is None and self.craving is None and self.language is None


async def recall(wa_id: str) -> Context:
    """What this diner is in the middle of, if anything.

    Returns an empty `Context` when there is no memory, when Redis is
    unreachable, and when the memory is unconfigured — three situations the
    caller must treat identically, because the correct behaviour in all three
    is the stateless one.
    """
    client = ratelimit.redis_client()
    if client is None or not wa_id:
        return Context()
    try:
        raw = await client.get(_key(wa_id))
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        log.warning("platform memory unreadable (%s); answering statelessly", exc)
        return Context()
    if not raw:
        return Context()
    try:
        stored = json.loads(raw)
    except (TypeError, ValueError):
        return Context()
    if not isinstance(stored, dict):
        return Context()

    pin = None
    lat, lng = stored.get("lat"), stored.get("lng")
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
        if -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
            pin = (float(lat), float(lng))
    language = stored.get("lang")
    return Context(
        pin=pin,
        craving=_craving_from_json(stored.get("craving")),
        language=language if language in _REGISTERS else None,
    )


async def remember(
    wa_id: str,
    *,
    pin: tuple[float, float] | None = None,
    craving: Craving | None = None,
    language: str | None = None,
) -> None:
    """Hold a pin, a craving, or both, for one TTL.

    ⚠️ MERGES RATHER THAN REPLACES, WHICH IS THE WHOLE POINT. The facts arrive
    in separate messages and in any order, so a write that dropped the parts it
    was not given would re-break exactly the pairing this exists to fix — and
    would do it asymmetrically, working when the pin came second and not when
    it came first.

    ⚠️ AND THE TTL IS RE-ARMED ON EVERY WRITE, so ten minutes means ten minutes
    of silence rather than ten minutes from the start of a conversation. A diner
    still choosing at minute eleven is mid-conversation, not a stale record.

    Never raises. A memory that cannot be written costs the nag it was added to
    prevent; a memory that can raise costs the diner their answer.
    """
    client = ratelimit.redis_client()
    if client is None or not wa_id:
        return
    if pin is None and craving is None and language is None:
        return

    known = await recall(wa_id)
    if pin is None:
        pin = known.pin
    if craving is None or craving.is_empty():
        craving = known.craving
    if language is None or language not in _REGISTERS:
        language = known.language

    payload: dict = {}
    if pin is not None:
        payload["lat"] = round(pin[0], COORD_DP)
        payload["lng"] = round(pin[1], COORD_DP)
    stored_craving = _craving_to_json(craving)
    if stored_craving is not None:
        payload["craving"] = stored_craving
    if language in _REGISTERS:
        payload["lang"] = language
    if not payload:
        return

    try:
        await client.set(
            _key(wa_id),
            json.dumps(payload, separators=(",", ":")),
            ex=settings.platform_memory_ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        log.warning("platform memory unwritable (%s); continuing", exc)


async def forget(wa_id: str) -> None:
    """Drop everything held for this diner.

    Called when a conversation reaches an end the diner chose — they were given
    their picks and tapped away to a kitchen's own WhatsApp — so the memory
    lasts the length of a question rather than the length of its TTL whenever
    the shorter of the two is knowable.
    """
    client = ratelimit.redis_client()
    if client is None or not wa_id:
        return
    try:
        await client.delete(_key(wa_id))
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        log.warning("platform memory could not be cleared (%s); it will expire", exc)
