"""Is this a real PAN?

Ten characters, and the layout carries meaning:

    A A A C A 0 0 0 0 A
    ^^^^^ ^ ^ ^^^^^^^ ^
    |     | |    |    check letter
    |     | |    serial
    |     | first letter of the holder's surname or entity name
    |     holder type — C company, F firm/LLP, P individual, T trust, H HUF
    alphabetic series

⚠️ SHAPE ONLY, AND DELIBERATELY NOT MORE. The tenth character IS a check letter,
but the algorithm producing it has never been published by the Income Tax
Department — every "PAN checksum" in circulation is reverse-engineered and they
disagree with each other on real numbers. Refusing a valid PAN because a guessed
checksum said so would block a real restaurant at the one moment a rep is
standing in it. Contrast `app/invoicing/gstin.py`, where the check digit IS
specified, IS enforced, and catches a transposition that would otherwise name a
different real taxpayer on a dinner bill.

⚠️ THE HOLDER TYPE IS NOT ENFORCED EITHER, AND THAT IS NOT AN OVERSIGHT. The
fourth character says what kind of entity holds the number, and 'P' means an
individual — which reads wrong for a field called "business PAN" and is not
wrong. A sole proprietorship has no PAN of its own: the proprietor's personal
PAN *is* the business's, and that is the commonest shape of kitchen on this
platform. Refusing 'P' would reject the majority case.

WHAT ACTUALLY CATCHES A TYPO HERE is `gstin_agrees` below, used when a
restaurant supplies both numbers — a GSTIN embeds the holder's PAN, so the two
check each other for free.
"""

from __future__ import annotations

import re

#: Five letters, four digits, one letter. The only rule that is knowable
#: without the Department's algorithm.
_SHAPE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


class InvalidPAN(ValueError):
    """The number is not a PAN. The message is shown to an operator."""


def normalise(raw: str) -> str:
    """Trim and upper-case. Spaces are how people read these off a card."""
    return "".join(raw.split()).upper()


def validate(raw: str) -> str:
    """Return the normalised PAN, or raise `InvalidPAN` saying why.

    The messages name the specific failure rather than "invalid PAN": somebody
    retyping ten characters off a laminated card needs to know whether they got
    the length or the layout wrong.
    """
    value = normalise(raw)

    if len(value) != 10:
        raise InvalidPAN(f"A PAN is 10 characters; this one has {len(value)}.")
    if not _SHAPE.match(value):
        raise InvalidPAN(
            "That is not the shape of a PAN — five letters, four digits, then "
            "one letter, like AAACA0000A."
        )
    return value


def gstin_agrees(pan: str, gstin: str) -> bool:
    """Whether a GSTIN was issued against this PAN.

    ⚠️ THE ONLY REAL CHECK ON A PAN THIS CODEBASE HAS. Characters 3-12 of a
    GSTIN *are* the holder's PAN, so a restaurant that supplies both has handed
    over the same ten characters twice — and a mismatch means one of them is
    mistyped. That is worth refusing at the write boundary, because both numbers
    end up on a tax invoice.

    Callers must only reach here with both values present; a missing number is
    a different question and is not this function's to answer.
    """
    from app.invoicing.gstin import pan_of

    return normalise(pan) == pan_of(gstin)
