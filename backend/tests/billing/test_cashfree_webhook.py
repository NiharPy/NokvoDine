"""The webhook signature, pinned against a digest computed by hand.

⚠️ THE SAME DISCIPLINE `test_payu_hash.py` APPLIED TO THE CHAIN IT REPLACES,
aimed at the opposite property. PayU hashed a named field list, so the risk was
getting the ORDER wrong. Cashfree signs the raw bytes, so the risk is
**verifying against bytes we produced instead of the bytes they sent** — a
mistake that passes every test written carelessly, because a dict we serialise
ourselves round-trips perfectly.

Every test here is about that inversion.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from app.billing import cashfree
from app.core.config import settings

SECRET = "test-webhook-secret"
TIMESTAMP = "1757836800"

#: ⚠️ THE EXACT BYTES, WITH CASHFREE'S SPACING, NOT PYTHON'S. Written as a
#: literal rather than `json.dumps(...)` of a dict, because a vector built the
#: way the code builds it agrees with the code by construction and proves
#: nothing — the lesson §129's PayU vector recorded.
RAW = (
    b'{"data":{"order":{"order_id":"nk7-2609-abcd1234","order_amount":1500.00},'
    b'"payment":{"payment_status":"SUCCESS","cf_payment_id":"5114910"}},'
    b'"type":"PAYMENT_SUCCESS_WEBHOOK"}'
)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "cashfree_webhook_secret", SECRET)


def _sign(raw: bytes, timestamp: str = TIMESTAMP, secret: str = SECRET) -> str:
    """Cashfree's algorithm, written out independently of the module."""
    digest = hmac.new(secret.encode(), timestamp.encode() + raw, hashlib.sha256)
    return base64.b64encode(digest.digest()).decode()


def test_a_genuine_webhook_verifies():
    assert cashfree.verify_webhook(RAW, TIMESTAMP, _sign(RAW)) is True


def test_the_signed_string_is_timestamp_then_body():
    """⚠️ THE ORDER IS NOT COMMUTATIVE AND BOTH HALVES ARE PLAUSIBLE.

    `body + timestamp` is the shape a careless reading produces, and it fails
    against Cashfree with a message that names nothing.
    """
    wrong = base64.b64encode(
        hmac.new(SECRET.encode(), RAW + TIMESTAMP.encode(), hashlib.sha256).digest()
    ).decode()

    assert cashfree.verify_webhook(RAW, TIMESTAMP, wrong) is False


def test_a_reserialised_body_does_not_verify():
    """⚠️ **THE WHOLE POINT OF THE MIGRATION'S RISKIEST CHANGE.**

    Parse Cashfree's JSON and dump it again and you get semantically identical
    bytes with different spacing — and a signature that no longer matches. A
    route that parses before it verifies would pass its own tests forever and
    reject every live webhook. `verify_webhook` takes `bytes` precisely so this
    cannot be written by accident, and this test is what says so out loud.
    """
    signature = _sign(RAW)
    reserialised = json.dumps(json.loads(RAW)).encode()

    assert reserialised != RAW, "the fixture must actually differ once re-dumped"
    assert cashfree.verify_webhook(reserialised, TIMESTAMP, signature) is False


def test_an_altered_amount_does_not_verify():
    """The property the signature exists for: money cannot be edited in flight."""
    tampered = RAW.replace(b'"order_amount":1500.00', b'"order_amount":1.00')

    assert cashfree.verify_webhook(tampered, TIMESTAMP, _sign(RAW)) is False


def test_a_replayed_timestamp_does_not_verify():
    """The timestamp is inside the digest, so it cannot be swapped out."""
    assert cashfree.verify_webhook(RAW, "1757840400", _sign(RAW)) is False


def test_another_merchants_secret_does_not_verify():
    assert cashfree.verify_webhook(RAW, TIMESTAMP, _sign(RAW, secret="someone-else")) is False


def test_an_unset_secret_refuses_rather_than_accepts(monkeypatch):
    """⚠️ UNSET IS NOT "CHECKING IS OFF".

    It would mean this deployment marks any restaurant paid for anyone who finds
    the URL. `payu.verify_response` failed closed on an unset salt and the
    reasoning does not belong to the gateway.
    """
    monkeypatch.setattr(settings, "cashfree_webhook_secret", "")

    assert cashfree.verify_webhook(RAW, TIMESTAMP, _sign(RAW)) is False


@pytest.mark.parametrize("timestamp,signature", [("", "x"), ("1", ""), ("", "")])
def test_a_missing_header_refuses(timestamp, signature):
    assert cashfree.verify_webhook(RAW, timestamp, signature) is False


def test_the_comparison_is_constant_time():
    """A signature check that short-circuits leaks the secret one byte at a time."""
    import inspect

    source = inspect.getsource(cashfree.verify_webhook)
    assert "compare_digest" in source


# ------------------------------------------------------------------ the money


@pytest.mark.parametrize(
    ("paise", "expected"),
    [
        (150_000, 1500.00),
        (150, 1.50),
        (1, 0.01),
        (99, 0.99),
        (750_000, 7500.00),
        (0, 0.00),
    ],
)
def test_paise_become_rupees_exactly(paise, expected):
    """⚠️ ONE CONVERSION, WITH INTEGER ARITHMETIC FIRST.

    `paise / 100` is a float the whole way down and can land a fraction off on a
    large value; splitting whole from remainder keeps the rupee part exact. PayU
    refused a mis-rendered amount with a message naming no field — Cashfree is
    milder, which is exactly why the rule needs a test rather than a scar.
    """
    assert cashfree.rupees(paise) == expected


def test_a_large_amount_does_not_drift():
    """Ten lakh rupees, where a naive float division starts showing."""
    assert cashfree.rupees(100_000_000) == 1_000_000.00
