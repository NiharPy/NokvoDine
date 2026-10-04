"""Table codes: the shape, and the one collision that would be invisible.

⚠️ **THE TEST THAT MATTERS MOST IS `test_a_table_code_is_never_read_as_an_order
_code`.** `app/api/webhooks.py` scans every inbound message for
`\\bND[A-Z0-9]{4,14}\\b` to catch somebody quoting an order code, and it runs on
the same text a table scan arrives in. A table code matching that pattern would
be swallowed by the tracking lookup before dine-in ever saw it — the diner would
get "no such order" instead of a menu, and nothing would error. The prefix is
what prevents it, so the prefix is what is pinned.
"""

from __future__ import annotations

import re

from app.dine_in import codes

#: The scan in `app/api/webhooks.py:363`, copied verbatim rather than imported.
#:
#: ⚠️ **COPIED ON PURPOSE, WHICH IS THE OPPOSITE OF THIS REPOSITORY'S USUAL
#: RULE.** Importing it would make this test pass automatically if somebody
#: widened that pattern to cover `TBL…` — and "the two patterns still agree
#: with each other" is not the property worth having. What matters is that a
#: table code cannot be read as an order code by the regex as written, so the
#: regex as written is what the test holds.
_ORDER_CODE = re.compile(r"\bND[A-Z0-9]{4,14}\b")


def test_a_code_looks_like_a_code():
    code = codes.mint()
    assert codes.PATTERN.fullmatch(code), code
    assert len(code) == codes.LENGTH == 8
    assert code.startswith("TBL")


def test_the_alphabet_has_nothing_a_waiter_would_misread():
    """0/O and 1/I/L are what somebody dictating a code down a service counter
    gets wrong, and a code nobody can read aloud is a support call."""
    for banned in "01OIL":
        assert banned not in codes.ALPHABET


def test_codes_do_not_repeat():
    """Not a uniqueness guarantee — `unique_code` is what provides that against
    the database. This catches a generator that has stopped being random at
    all, which would otherwise surface as every table sharing one code."""
    assert len({codes.mint() for _ in range(200)}) > 190


def test_a_table_code_is_never_read_as_an_order_code():
    """⚠️ **THE COLLISION THAT WOULD HAVE BEEN SILENT.**

    An `ND`-prefixed table code — `NDT7X2K` reads perfectly well on a sticker —
    matches the order-code scan exactly, so every scan of that table would be
    answered with "no such order".
    Run over many minted codes rather than one, because a prefix is a property
    of the generator and a single sample proves nothing about it.
    """
    for _ in range(200):
        code = codes.mint()
        assert not _ORDER_CODE.search(code), code
        assert not _ORDER_CODE.search(f"Hi! I'd like to order — {code}"), code


# ------------------------------------------------------------------ the scan


def test_the_scan_finds_a_code_in_an_edited_message():
    """⚠️ WHATSAPP LETS A DINER TYPE BEFORE THEY SEND.

    The prefilled text is a suggestion, not a contract: a diner may greet the
    restaurant, delete half of it, or drop an emoji in the middle. A matcher
    requiring the whole message would fail on every one of those and leave them
    at a greeting that cannot see their table.
    """
    assert codes.find("Hi! I'd like to order — TBLK7M2P") == "TBLK7M2P"
    assert codes.find("hello!! TBLK7M2P 😀 we are 4 people") == "TBLK7M2P"
    assert codes.find("TBLK7M2P") == "TBLK7M2P"


def test_the_scan_is_case_insensitive():
    """A diner retyping a scuffed sticker types in lower case. The order-code
    scan uppercases for this reason and so does this one."""
    assert codes.find("i am at tblk7m2p") == "TBLK7M2P"


def test_the_scan_refuses_what_is_not_a_code():
    """A code embedded in a longer run of characters is NOT a code — `\\b` is
    what stops `TBLK7M2PX` resolving to somebody else's table."""
    assert codes.find("no code here") is None
    assert codes.find("TBLK7M2") is None, "too short"
    assert codes.find("TBLK7M2PX") is None, "too long"
    assert codes.find("TBL0OIL1") is None, "excluded characters"
    assert codes.find("xTBLK7M2P") is None, "not on a word boundary"
