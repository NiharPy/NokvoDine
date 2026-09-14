"""The one-off payment hash, pinned against a chain written out by hand.

⚠️ THE SAME DISCIPLINE `tests/billing/test_payu_hash.py` APPLIES TO ITS
SIBLING, and for the same reason: getting the number of empty `udf` slots wrong
is the single most common PayU integration failure, and PayU's refusal does not
say which field was wrong. A vector computed independently of the code is the
only thing that catches it before a restaurant does.
"""

from __future__ import annotations

import hashlib

import pytest

from app.billing import payu
from app.core.config import settings

KEY = "testkey"
SALT = "testsalt"


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", KEY)
    monkeypatch.setattr(settings, "payu_salt", SALT)
    monkeypatch.setattr(settings, "payu_mode", "test")


def _expect(raw: str) -> str:
    return hashlib.sha512(raw.encode()).hexdigest()


def _params(**over):
    base = {
        "txnid": "mk7-2609-abcd1234",
        "amount_paise": 150_000,
        "productinfo": "NOKVO Dine campaign",
        "firstname": "Nihar",
        "email": "owner@example.com",
        "phone": "919000000001",
        "surl": "https://dine.nokvo.org/ok",
        "furl": "https://dine.nokvo.org/no",
    }
    base.update(over)
    return payu.oneoff_checkout_params(**base)


def test_the_chain_has_five_udfs_and_five_reserved_slots():
    """⚠️ ELEVEN PIPES BETWEEN `email` AND THE SALT, AND THE COUNT IS THE TEST.

    Ten empty fields — `udf1`–`udf5` then the five reserved `udf6`–`udf10`
    slots PayU never returns — separated by ten pipes, plus the one before the
    salt. Written out as a literal rather than built from the same tuples the
    code uses, because a vector assembled the way the code assembles it agrees
    with the code by construction and proves nothing.

    This caught a miscount on its first run. It was the count in this docstring
    that was wrong, not `oneoff_request_hash` — which is the outcome a vector
    is supposed to have either way.
    """
    fields = _params()

    expected = _expect(
        f"{KEY}|mk7-2609-abcd1234|1500.00|NOKVO Dine campaign|Nihar"
        f"|owner@example.com|||||||||||{SALT}"
    )

    assert fields["hash"] == expected


def test_it_differs_from_the_mandate_hash():
    """⚠️ THE TWO CHAINS ARE NOT INTERCHANGEABLE.

    `request_hash` inserts `si_details` before the salt. If these ever produced
    the same digest for the same fields, one of them would be wrong.
    """
    fields = _params()
    details = payu.si_details(
        amount_paise=150_000,
        start=__import__("datetime").date(2026, 9, 14),
        end=__import__("datetime").date(2027, 9, 14),
    )

    assert payu.request_hash(fields, details) != fields["hash"]


def test_no_standing_instruction_is_registered():
    """⚠️ A CAMPAIGN IS ONE PAYMENT, NOT A TWELVE-MONTH MANDATE.

    §124 warns about a gateway that "can charge a real card and register a real
    twelve-month mandate against a real owner". Reusing `checkout_params` here
    would do exactly that to somebody buying one campaign.
    """
    fields = _params()

    assert "si" not in fields
    assert "si_details" not in fields


def test_the_posted_field_set_is_exactly_what_is_hashed():
    """A page that adds a helpful field invalidates the signature."""
    fields = _params()

    assert set(fields) == {
        "key", "txnid", "amount", "productinfo", "firstname", "email",
        "phone", "surl", "furl", "api_version", "hash",
    }


def test_the_amount_is_rupees_with_two_decimals():
    """1,000 recipients at ₹1.50 is ₹1,500.00, and PayU wants it written so."""
    assert _params(amount_paise=150_000)["amount"] == "1500.00"
    assert _params(amount_paise=150)["amount"] == "1.50"


def test_it_refuses_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "")

    with pytest.raises(payu.NotConfigured):
        _params()
