"""The payloads that move money outward, pinned to what the sandbox accepted.

⚠️ EVERY SHAPE HERE WAS PROVEN AGAINST THE LIVE SANDBOX ON 2026-09-15, not read
off a documentation page. Four plausible spellings of the split endpoint
answered `"endpoint or method is not valid"`; `business_type: "Food"` was
refused with the whole accepted list in the message. These tests exist so that
work is not repeated by someone who assumes the obvious spelling is right.
"""

import pytest

from app.billing import cashfree

pytestmark = pytest.mark.asyncio


@pytest.fixture
def sent(monkeypatch):
    """Capture what would go to Cashfree, without going."""
    calls = []

    async def _call(method, path, *, json=None, idempotency_key=None):
        calls.append({"method": method, "path": path, "json": json,
                      "idempotency_key": idempotency_key})
        return {"status": "ACTIVE"}

    monkeypatch.setattr(cashfree, "_call", _call)
    return calls


# --------------------------------------------------------------- refunds


async def test_a_refund_names_the_order_and_carries_our_own_id(sent):
    await cashfree.refund("dk42-2609-abcd", "rf-dk42", 47550, note="rejected")
    (call,) = sent
    assert call["method"] == "POST"
    # ⚠️ THE PATH THAT ACTUALLY EXISTS. `/refunds` under the order, verified.
    assert call["path"] == "/orders/dk42-2609-abcd/refunds"
    assert call["json"]["refund_id"] == "rf-dk42"
    # Rupees, not paise — `rupees()` is the only conversion.
    assert call["json"]["refund_amount"] == 475.50
    assert call["json"]["refund_note"] == "rejected"


async def test_a_refund_without_a_note_omits_the_field(sent):
    await cashfree.refund("dk1", "rf1", 100)
    assert "refund_note" not in sent[0]["json"]


# ---------------------------------------------------------------- vendors

async def test_vendor_retry_reuses_a_uuid_idempotency_key(sent):
    from uuid import UUID

    fields = dict(vendor_id="rest7", name="Kitchen", email="owner@example.com",
                  phone="9000000000", account_number="000123456789",
                  ifsc="YESB0000262", account_holder="Kitchen Owner")
    await cashfree.create_vendor(**fields)
    await cashfree.create_vendor(**fields)
    assert str(UUID(sent[0]["idempotency_key"])) == sent[1]["idempotency_key"]


async def test_diner_order_expiry_is_sent_to_cashfree(sent):
    expiry = "2026-09-15T13:00:00+00:00"
    await cashfree.create_order(order_id="dk1-2609-abcd", amount_paise=12345,
                               customer_id="diner1", customer_phone="9000000000",
                               expires_at=expiry)
    assert sent[0]["json"]["order_expiry_time"] == expiry
    assert sent[0]["json"]["order_amount"] == 123.45


async def test_creating_a_vendor_sends_the_business_type_cashfree_accepts(sent):
    """⚠️ ONE OF CASHFREE'S OWN 36 STRINGS. "Food" is refused outright."""
    await cashfree.create_vendor(
        vendor_id="rest7", name="Paradise Biryani", email="a@b.com",
        phone="9000000000", account_number="026291800001191",
        ifsc="YESB0000262", account_holder="Paradise Biryani",
        pan="AAACA0000A", gstin="36AAACA0000A1ZV",
    )
    (call,) = sent
    assert call["path"] == "/easy-split/vendors"
    assert call["json"]["kyc_details"]["business_type"] == "Food and Beverages"
    assert call["json"]["kyc_details"]["pan"] == "AAACA0000A"
    assert call["json"]["kyc_details"]["gst"] == "36AAACA0000A1ZV"
    assert call["json"]["bank"] == {
        "account_number": "026291800001191",
        "account_holder": "Paradise Biryani",
        "ifsc": "YESB0000262",
    }


async def test_the_penny_drop_is_always_asked_for(sent):
    """⚠️ THE ONLY THING BETWEEN A MISTYPED IFSC AND A STRANGER'S ACCOUNT."""
    await cashfree.create_vendor(
        vendor_id="r", name="n", email="a@b.com", phone="9000000000",
        account_number="123456789", ifsc="YESB0000262", account_holder="n",
    )
    assert sent[0]["json"]["verify_account"] is True
    # A restaurant has no reason to reach Cashfree's dashboard.
    assert sent[0]["json"]["dashboard_access"] is False


async def test_missing_pan_and_gstin_are_omitted_not_sent_empty(sent):
    await cashfree.create_vendor(
        vendor_id="r", name="n", email="a@b.com", phone="9000000000",
        account_number="123456789", ifsc="YESB0000262", account_holder="n",
    )
    kyc = sent[0]["json"]["kyc_details"]
    assert "pan" not in kyc and "gst" not in kyc


# ----------------------------------------------------------------- splits


async def test_only_the_restaurants_share_is_split(sent):
    """⚠️ THE REMAINDER IS NOKVO'S FEE, AND IT IS NEVER SENT EXPLICITLY.

    Cashfree settles whatever is not split to the platform merchant. Sending a
    second entry for the ₹7.50 would be a number that can disagree with the
    first; arithmetic cannot.
    """
    await cashfree.split_order("dk42", vendor_id="rest7", vendor_paise=47550)
    (call,) = sent
    assert call["path"] == "/easy-split/orders/dk42/split"
    assert call["json"]["split"] == [{"vendor_id": "rest7", "amount": 475.50}]
    # One order settles once; an open order could be split twice by a retry.
    assert call["json"]["disable_split"] is True


# ------------------------------------------------------------- readiness


async def test_a_vendor_in_bank_validation_is_not_ready(monkeypatch):
    """⚠️ A SUCCESSFUL create_vendor RETURNS `IN_BANK_VALIDATION`, NOT `ACTIVE`.

    Measured against the sandbox. Treating a 200 as "this kitchen can be paid"
    is how a diner's money is collected for an account nobody validated.
    """
    async def _call(method, path, *, json=None):
        return {"status": "IN_BANK_VALIDATION"}
    monkeypatch.setattr(cashfree, "_call", _call)
    assert await cashfree.vendor_ready("rest7") is False


async def test_an_active_vendor_is_ready(monkeypatch):
    async def _call(method, path, *, json=None):
        return {"status": "ACTIVE"}
    monkeypatch.setattr(cashfree, "_call", _call)
    assert await cashfree.vendor_ready("rest7") is True


async def test_readiness_fails_closed_when_cashfree_cannot_be_reached(monkeypatch):
    async def _call(method, path, *, json=None):
        raise cashfree.CashfreeError("could not reach Cashfree")
    monkeypatch.setattr(cashfree, "_call", _call)
    assert await cashfree.vendor_ready("rest7") is False


# ------------------------------------------- what Cashfree will actually accept


@pytest.mark.parametrize("raw,expected", [
    ("Domino's Pizza", "Dominos Pizza"),
    ("Kumar's (Jubilee Hills)", "Kumars Jubilee Hills"),
    ("Cafe #1, Road No.5", "Cafe 1 Road No.5"),
    ("Biryani & Co.", "Biryani & Co."),      # `. / - &` are allowed, kept
    ("!!!", "NOKVO Dine restaurant"),        # nothing left is not a name
])
def test_a_vendor_name_is_stripped_to_what_the_gateway_takes(raw, expected):
    """⚠️ REAL RESTAURANTS ARE FULL OF APOSTROPHES, AND CASHFREE REFUSES THEM.

    Their vendor API allows letters, digits and `. / - &` — nothing else. A
    name with an apostrophe is rejected outright, and before 2026-09-15 that
    surfaced to the operator as "try again in a moment", which could never
    succeed.
    """
    from app.orders.payments import _vendor_name

    assert _vendor_name(raw) == expected


async def test_a_refusal_and_an_outage_are_different_errors():
    """⚠️ RETRYING A 400 CANNOT SUCCEED, SO IT MUST NOT SAY "TRY AGAIN"."""
    refused = cashfree.CashfreeError("name : invalid", status_code=400)
    unreachable = cashfree.CashfreeError("could not reach Cashfree")

    assert refused.status_code == 400
    assert unreachable.status_code is None
