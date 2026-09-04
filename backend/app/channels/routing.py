"""Which restaurant does this inbound message belong to?

README §7/§13 settled it: the tenant resolves from `phone_number_id` on the
WhatsApp side and from the session on the console side. This is the WhatsApp
side.

IT FAILS CLOSED, AND THAT IS THE WHOLE DESIGN.

An unrecognised `phone_number_id` returns `None`. It does not fall back to "the
first restaurant", to `settings`, or to a default tenant. `app/core/tenancy.py`
already states the reason for the console path and it is the same here: a
cross-tenant menu or order leak is the failure that ends a Tech Provider
relationship. During a provider cutover there is a window where messages could
arrive from two directions at once, which is exactly when a permissive
fallback would do its damage.

An unresolved delivery is still RECORDED. `processed_messages.restaurant_id` is
nullable precisely so that "a delivery can be rejected before the tenant is
known — an unknown phone_number_id still needs recording so retries stay
deduped" (`app/models/messaging.py`). Dropping it silently would mean Meta
retries it forever and nothing anywhere shows why.
"""

from __future__ import annotations

import logging
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.whatsapp import ACTIVE, WhatsAppAccount

log = logging.getLogger("nokvo.channels.routing")

# Tenant resolution runs on every inbound message, and the mapping changes only
# when a restaurant onboards or migrates. A short TTL keeps a hot path off the
# database without making a cutover wait minutes to take effect.
_CACHE_TTL_SECONDS = 60.0

_cache: dict[str, tuple[float, int | None]] = {}


def invalidate(phone_number_id: str | None = None) -> None:
    """Drop cached resolutions.

    MUST be called after any write that changes the mapping — onboarding
    completing, a migration flipping providers, a connection being retired.
    A stale entry here routes a live diner's message to the wrong tenant or to
    nowhere, so callers treat this as part of the write, not as an
    optimisation to remember later.
    """
    if phone_number_id is None:
        _cache.clear()
    else:
        _cache.pop(phone_number_id, None)


async def resolve_tenant(db: AsyncSession, phone_number_id: str | None) -> int | None:
    """The restaurant this number belongs to, or None.

    Only accounts in an ACTIVE state resolve. A `retired` connection whose row
    still holds the old number must not keep receiving orders, and a `pending`
    one has no kitchen behind it yet.
    """
    if not phone_number_id:
        return None

    now = time.monotonic()
    cached = _cache.get(phone_number_id)
    if cached and now < cached[0]:
        return cached[1]

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.phone_number_id == phone_number_id,
                WhatsAppAccount.status.in_(ACTIVE),
            )
        )
    ).scalar_one_or_none()

    restaurant_id = account.restaurant_id if account else None
    _cache[phone_number_id] = (now + _CACHE_TTL_SECONDS, restaurant_id)

    if restaurant_id is None and phone_number_id != settings.platform_phone_number_id:
        # ⚠️ NOKVO'S OWN NUMBER IS EXCLUDED, AND IT IS NOT AN EXCEPTION TO THE
        # RULE — it is the rule. The platform bot's number belongs to no tenant
        # BY DEFINITION, so it resolves to None on every single message, and
        # warning about it would drown the three cases below in the one that is
        # working correctly. `app/api/webhooks.py` handles it a line later.
        #
        # Warning, not debug, for everything else. That is either an attacker, a
        # misconfigured subscription, or a restaurant whose connection was
        # retired while diners were still messaging it — all three are worth
        # seeing.
        log.warning(
            "inbound for unknown phone_number_id %s — no active tenant",
            phone_number_id,
        )
    return restaurant_id


def iter_messages(payload: dict):
    """Walk a Meta-shaped webhook envelope.

    Shared by both inbound routes because Gupshup's v3 subscription delivers
    this exact structure. Yields `(phone_number_id, contacts, message)` per
    inbound message.

    Mirrors `webhook.py:handle_payload`, which is the code path a Meta reviewer
    may re-test — the shape is not guessed.
    """
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            metadata = value.get("metadata", {})
            phone_number_id = metadata.get("phone_number_id")
            contacts = value.get("contacts", [])
            for message in value.get("messages", []):
                yield phone_number_id, contacts, message


def iter_statuses(payload: dict):
    """Walk delivery statuses out of the same envelope."""
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            phone_number_id = value.get("metadata", {}).get("phone_number_id")
            for status in value.get("statuses", []):
                yield phone_number_id, status


#: The two fields Meta may deliver an echo under. `message_echoes` is a Cloud
#: API business sending through the app it is registered to; `smb_message_echoes`
#: is Coexistence — the owner typing in the WhatsApp Business app on a number
#: NOKVO also sends from. Both mean "the business said this", never the diner.
ECHO_FIELDS = frozenset({"message_echoes", "smb_message_echoes"})

#: ⚠️ WHERE THE ECHOES ACTUALLY ARE, AND IT IS NOT NAMED AFTER THE FIELD.
#: Meta's own reference for `smb_message_echoes` shows — in the syntax block and
#: again in the worked example — an envelope whose `field` is
#: `"smb_message_echoes"` and whose array is at `value["message_echoes"]`:
#:
#:     "value": { "metadata": {...}, "message_echoes": [ ... ] },
#:     "field": "smb_message_echoes"
#:
#: Reading `value[field]` therefore finds NOTHING on the Coexistence path, which
#: is the path this feature exists for — the owner answering a diner by hand in
#: the WhatsApp Business app. It fails silently: no error, no log, just a bot
#: that keeps talking over its own owner. See README §81.
ECHO_KEY = "message_echoes"


def iter_echoes(payload: dict):
    """Walk messages the BUSINESS sent, out of the same envelope shape.

    ⚠️ KEYS OFF `change["field"]`, UNLIKE `iter_messages` ABOVE. An echo lives
    at `value["message_echoes"]`, never at `value["messages"]`, so
    `iter_messages` already ignores every echo envelope by construction — it
    never reads `field` at all. That has to stay true: an echo reaching the
    diner pipeline would mean the bot trying to answer its own owner.
    `handle_account_updates` in `app/api/webhooks.py` is the existing precedent
    for reading `field` this way.

    ⚠️ BUT THE FIELD ONLY DECIDES *WHETHER* THIS IS AN ECHO ENVELOPE — IT DOES
    NOT NAME THE ARRAY. This used to read `value[field]`, which is wrong for
    `smb_message_echoes` and was wrong in exactly the direction nobody would
    notice; see `ECHO_KEY` above. The fallback below is belt-and-braces: if Meta
    ever does key an array by its own field name, tolerating both shapes costs
    one `or`, and the alternative — dropping an echo — is the bot talking over
    an owner mid-conversation.

    Yields `(phone_number_id, echo)`. `echo` carries at least `id`, `from`,
    `to` — see `app/api/webhooks.py:handle_echoes` for what is read.
    """
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            field = change.get("field")
            if field not in ECHO_FIELDS:
                continue
            value = change.get("value", {})
            phone_number_id = value.get("metadata", {}).get("phone_number_id")
            for echo in value.get(ECHO_KEY) or value.get(field) or []:
                yield phone_number_id, echo
