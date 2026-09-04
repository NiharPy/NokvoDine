"""Is this a real GSTIN?

A GSTIN is 15 characters and carries its own check digit, so a typo is
detectable without asking anybody. That matters more here than it usually does
for a format check: the number is printed on a tax document, and a transposed
digit produces a document that names a DIFFERENT REAL TAXPAYER — one who has no
idea their registration is on somebody's dinner bill.

    22 AAAAA0000A 1 Z 5
    ^^ ^^^^^^^^^^ ^ ^ ^
    |  |          | | checksum
    |  |          | fixed 'Z' for a normal registration
    |  |          entity code, 1-9 or A-Z
    |  the holder's PAN
    state code, 01-38 (and 97 for offshore)

⚠️ VALIDATED, NEVER CORRECTED. A near-miss is refused and handed back to the
operator. The same rule `app/taste/vocabulary.py` states for concepts and
`app/menu/json_import.py` for dish names, and it is strictest here: silently
"fixing" a checksum would invent a registration number.
"""

from __future__ import annotations

import re

#: Position in this alphabet IS the digit's value — 0-9 then A-Z, base 36.
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

#: 01-38 are the states and union territories; 97 is "other territory" for
#: offshore supplies. Anything else is not a place India issues GSTINs for.
_VALID_STATE_CODES = frozenset(
    [f"{n:02d}" for n in range(1, 39)] + ["97"]
)

#: Shape first, so the checksum only ever runs on something the right size.
#: The 14th character is 'Z' for an ordinary registration; the loose class is
#: deliberate, because a few legitimate series use other letters there and
#: refusing them would block a real restaurant over a rule we half-remember.
_SHAPE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z][A-Z][0-9A-Z]$")


class InvalidGSTIN(ValueError):
    """The number is not a GSTIN. The message is shown to an operator."""


def normalise(raw: str) -> str:
    """Trim and upper-case. Spaces are how people paste these."""
    return "".join(raw.split()).upper()


def checksum(first_fourteen: str) -> str:
    """The 15th character, by the standard weighted modulus.

    Alternating weights of 1 and 2 across base-36 values, each product folded
    by dividing by 36 and adding the remainder, then the complement mod 36.
    """
    total = 0
    for index, char in enumerate(first_fourteen):
        value = _ALPHABET.index(char)
        product = value * (2 if index % 2 else 1)
        total += product // 36 + product % 36
    return _ALPHABET[(36 - total % 36) % 36]


def validate(raw: str) -> str:
    """Return the normalised GSTIN, or raise `InvalidGSTIN` saying why.

    The messages name the specific failure rather than "invalid GSTIN": an
    operator retyping a 15-character string needs to know whether they got the
    length, the state or one character wrong.
    """
    value = normalise(raw)

    if len(value) != 15:
        raise InvalidGSTIN(
            f"A GSTIN is 15 characters; this one has {len(value)}."
        )
    if not _SHAPE.match(value):
        raise InvalidGSTIN(
            "That is not the shape of a GSTIN — it should read like "
            "22AAAAA0000A1Z5."
        )
    if value[:2] not in _VALID_STATE_CODES:
        raise InvalidGSTIN(f"{value[:2]} is not an Indian state code.")
    if checksum(value[:14]) != value[14]:
        # ⚠️ THE ONE THAT CATCHES A TRANSPOSITION, which is the mistake that
        # otherwise reaches a printed document naming somebody else.
        raise InvalidGSTIN(
            "That GSTIN's last character does not check out — one of the "
            "others is probably mistyped."
        )
    return value


def state_code(gstin: str) -> str:
    """The first two digits. Derived, never typed — see the model comment."""
    return normalise(gstin)[:2]


def pan_of(gstin: str) -> str:
    """The holder's PAN, which a GSTIN carries at characters 3-12.

    Derived, never typed — same rule as `state_code` above. It is what lets
    `app/kyc/pan.py:gstin_agrees` check a separately-entered PAN against this
    number without asking anybody.
    """
    return normalise(gstin)[2:12]
