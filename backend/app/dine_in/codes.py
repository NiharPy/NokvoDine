r"""Table codes — the string a diner's first message carries.

⚠️ **PUBLIC, STABLE, AND NOT A SECRET — WHICH MAKES THIS THE OPPOSITE OF
`app/self_delivery/tokens.py`.** Every token in that module is a bearer
credential: minted fresh, hashed before it is stored, expired within hours. A
table code is printed on a sticker, photographed by strangers and scanned for
months, so it is stored in plaintext and looked up directly — the way
`menu_items.slug` is. Reaching for `tokens.py` here would store a hash of
something already published on a table.

What a code grants is bounded on purpose: joining one table's open sitting at
one restaurant. Nothing else is reachable with it, rounds are prepaid, and staff
close the sitting — so somebody who photographs a code and scans it from home
pays for food they then have to come and collect.

⚠️ **THE ALPHABET EXCLUDES 0, O, 1, I AND L.** Staff read these aloud and type
them when a sticker is scuffed, and a code nobody can dictate is a support call.

⚠️ **AND THE PREFIX MUST NOT BE `ND`.** `app/api/webhooks.py` scans every
inbound message for `\bND[A-Z0-9]{4,14}\b` to catch an order code, on the same
text a table scan arrives in — so an `ND`-prefixed table code would be
swallowed by the tracking lookup before anything here saw it.
`tests/dine_in/test_codes.py` asserts no string can match both patterns.

⚠️ **ONE DEFINITION, FOR `app/menu/slugs.py`'s REASON.** The generator and the
scanner must agree about what a code looks like; two copies of this alphabet
diverge the day one of them gains a character, and the symptom is a code that
can be printed but never recognised. Import it; do not reimplement it.
"""

from __future__ import annotations

import re
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

#: Unambiguous when read off a sticker — no 0/O, no 1/I/L.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
PREFIX = "TBL"
BODY = 5

#: `TBL` + five characters. 31**5 is 28.6 million codes, and uniqueness is only
#: ever required WITHIN one restaurant — so a collision is a retry, not a
#: scaling concern. The length is chosen for the sticker, not the keyspace.
LENGTH = len(PREFIX) + BODY

PATTERN = re.compile(rf"\b{PREFIX}[{ALPHABET}]{{{BODY}}}\b")

#: A handful, because each is one indexed lookup and the odds of needing a
#: second are negligible. Exhausting them means something is wrong with the
#: randomness, not that the restaurant has too many tables — so it raises
#: rather than widening the code.
_ATTEMPTS = 8


def mint() -> str:
    """One random code. Not checked for uniqueness — see `unique_code`."""
    return PREFIX + "".join(secrets.choice(ALPHABET) for _ in range(BODY))


def find(text: str) -> str | None:
    """The first table code in a diner's message, or None.

    ⚠️ **IT SCANS, AND NEVER MATCHES THE WHOLE MESSAGE.** WhatsApp lets a diner
    edit a prefilled message before they send it, so "Table 7 · TBLK7M2P" may
    arrive with a greeting bolted on, a word deleted, or an emoji in the middle.
    Requiring an exact message would fail on every one of those and leave the
    diner at a greeting that cannot see their table.

    Uppercased first, which is what the order-code scan in `app/api/webhooks.py`
    does and for the same reason: a diner who retypes a scuffed code in lower
    case still lands at their table.
    """
    found = PATTERN.search(text.upper())
    return found.group(0) if found else None


async def unique_code(db: AsyncSession, rid: int) -> str:
    """A code no other table at this restaurant holds.

    Scoped to the restaurant because that is how it is resolved: the tenant
    comes from the Meta `phone_number_id` the scan arrives on
    (`app/channels/routing.py`), never from the code. Two restaurants sharing a
    code is therefore harmless, and demanding global uniqueness would be a
    constraint nothing enforces and nothing needs.

    ⚠️ **THE MODEL IS IMPORTED LAZILY, TO KEEP THE EDGE ONE-WAY.**
    `app/models/table.py` takes `LENGTH` from here to size its own column, so a
    module-level import back would close the circle — the same reason
    `app/orders/notify.py:_governed_by_v3` reaches into `payments` inside the
    function body and says so.
    """
    from app.models.table import RestaurantTable

    for _ in range(_ATTEMPTS):
        code = mint()
        clash = await db.scalar(
            select(RestaurantTable.id).where(
                RestaurantTable.restaurant_id == rid,
                RestaurantTable.code == code,
            )
        )
        if clash is None:
            return code
    raise RuntimeError(
        f"could not mint a free table code for restaurant {rid} "
        f"in {_ATTEMPTS} attempts"
    )
