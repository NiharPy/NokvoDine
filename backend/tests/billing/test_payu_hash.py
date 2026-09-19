"""The PayU hash chains, pinned against vectors computed independently.

⚠️ THE HIGHEST-VALUE FILE IN §124, BECAUSE THIS IS THE ONE PLACE WHERE BEING
WRONG IS INVISIBLE UNTIL A REAL PAYMENT. A wrong pipe count does not raise, does
not log and does not fail a type check — it produces a plausible 128-character
hex string that PayU refuses with a message naming no field.

⚠️ SO THE EXPECTED VALUES HERE ARE BUILT FROM THE PIPE STRING WRITTEN OUT IN
FULL, NOT BY CALLING THE FUNCTION UNDER TEST. A test that asserts
`request_hash(x) == request_hash(x)` passes with every pipe count and is worth
nothing. `_expect` below hashes a literal string a human can read against
PayU's documentation, one field at a time.
"""

from __future__ import annotations

import hashlib
import json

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
    """Hash a pipe string written out by hand. The independent half of a vector."""
    return hashlib.sha512(raw.encode()).hexdigest()


# ------------------------------------------------------------------- the money


@pytest.mark.parametrize(
    ("paise", "expected"),
    [
        (750_000, "7500.00"),
        (1, "0.01"),
        (10, "0.10"),
        (100, "1.00"),
        (99, "0.99"),
        (0, "0.00"),
        (750_050, "7500.50"),
        (1_00_00_000, "100000.00"),
    ],
)
def test_amount_field_is_always_two_decimal_places(paise, expected):
    assert payu.amount_field(paise) == expected


def test_amount_field_does_not_produce_the_float_shape():
    """⚠️ THE BUG THIS FUNCTION EXISTS FOR.

    `str(750_000 / 100)` is `"7500.0"` — one character short of what PayU
    hashed, refused with a message that says nothing about a decimal place.
    """
    assert payu.amount_field(750_000) != str(750_000 / 100)
    assert payu.amount_field(750_000) == "7500.00"


def test_amount_field_refuses_a_float():
    """Paise are integers (README §5). A float here means a caller divided
    somewhere it should not have, and silently accepting it would hide that."""
    with pytest.raises(payu.PayUError):
        payu.amount_field(7500.0)


def test_amount_field_refuses_a_bool():
    """`isinstance(True, int)` is True in Python, so this needs its own guard."""
    with pytest.raises(payu.PayUError):
        payu.amount_field(True)


def test_amount_field_refuses_a_negative():
    with pytest.raises(payu.PayUError):
        payu.amount_field(-1)


# ------------------------------------------------------------- si_details


def test_si_details_is_compact_json_with_no_spaces():
    """⚠️ A SPACE INSIDE THE HASHED STRING IS AS SIGNIFICANT AS A DIGIT.

    Python's default `json.dumps` puts one after every colon and comma.
    """
    from datetime import date

    got = payu.si_details(
        amount_paise=750_000, start=date(2026, 10, 18), end=date(2027, 9, 18)
    )
    assert " " not in got
    assert got == (
        '{"billingAmount":"7500.00","billingCurrency":"INR",'
        '"billingCycle":"MONTHLY","billingInterval":1,'
        '"paymentStartDate":"2026-10-18","paymentEndDate":"2027-09-18"}'
    )


def test_si_details_is_byte_stable_across_calls():
    """The same string must reach both the hash and the form field."""
    from datetime import date

    args = {
        "amount_paise": 750_000,
        "start": date(2026, 10, 18),
        "end": date(2027, 9, 18),
    }
    assert payu.si_details(**args) == payu.si_details(**args)


def test_si_details_carries_the_amount_in_payus_format():
    from datetime import date

    parsed = json.loads(
        payu.si_details(
            amount_paise=750_000, start=date(2026, 10, 1), end=date(2027, 9, 1)
        )
    )
    assert parsed["billingAmount"] == "7500.00"
    assert parsed["billingCurrency"] == "INR"
    assert parsed["billingCycle"] == "MONTHLY"
    assert parsed["billingInterval"] == 1


# ------------------------------------------------------------ the request hash


def test_request_hash_matches_a_hand_written_chain():
    """⚠️ THE PIPE COUNT, PINNED.

    PayU documents the SI request chain as

        key|txnid|amount|productinfo|firstname|email
           |udf1|udf2|udf3|udf4|udf5||||||si_details|SALT

    The six pipes after `udf5` are the five reserved udf6–udf10 slots. That is
    five empty fields, so with all five real udfs also empty there are TEN
    consecutive empty fields between `email` and `si_details`.
    """
    details = '{"billingAmount":"7500.00"}'
    fields = {
        "txnid": "nk1-2610-abcd",
        "amount": "7500.00",
        "productinfo": "NOKVO Dine growth_12",
        "firstname": "Deccan Dum House",
        "email": "owner@example.com",
    }

    # ⚠️ TEN EMPTY FIELDS MEANS ELEVEN SEPARATORS, NOT TWELVE, and writing the
    # pipes out as literal runs is how that goes wrong — the first draft of this
    # test had twelve and disagreed with correct code. `"|" * 11` cannot be
    # miscounted by eye.
    empties = "|" * 11
    raw = (
        f"{KEY}|nk1-2610-abcd|7500.00|NOKVO Dine growth_12|"
        f"Deccan Dum House|owner@example.com"
        f"{empties}"  # udf1..udf5 then reserved udf6..udf10, all empty
        f"{details}|{SALT}"
    )
    assert payu.request_hash(fields, details) == _expect(raw)


def test_request_hash_has_exactly_seventeen_pipes():
    """Eighteen fields, so seventeen separators. Counted, not assumed.

    This is the assertion that fails if somebody adds or removes an empty slot
    while refactoring, which is the realistic way this breaks.
    """
    details = "D"
    fields = {
        "txnid": "T",
        "amount": "A",
        "productinfo": "P",
        "firstname": "F",
        "email": "E",
    }
    # Rebuild the chain the way the module does, then count.
    chain = [KEY, "T", "A", "P", "F", "E", *[""] * 10, "D", SALT]
    assert len(chain) == 18
    assert "|".join(chain).count("|") == 17
    assert payu.request_hash(fields, details) == _expect("|".join(chain))


def test_request_hash_changes_with_the_amount():
    """The obvious property, worth an assertion: the amount is covered."""
    details = "D"
    base = {
        "txnid": "T",
        "amount": "7500.00",
        "productinfo": "P",
        "firstname": "F",
        "email": "E",
    }
    tampered = {**base, "amount": "1.00"}
    assert payu.request_hash(base, details) != payu.request_hash(tampered, details)


def test_request_hash_changes_with_si_details():
    """⚠️ So a mandate's recurrence cannot be edited in the browser."""
    fields = {
        "txnid": "T",
        "amount": "A",
        "productinfo": "P",
        "firstname": "F",
        "email": "E",
    }
    monthly = payu.request_hash(fields, '{"billingCycle":"MONTHLY"}')
    daily = payu.request_hash(fields, '{"billingCycle":"DAILY"}')
    assert monthly != daily


def test_request_hash_refuses_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "payu_salt", "")
    with pytest.raises(payu.NotConfigured):
        payu.request_hash({"txnid": "T", "amount": "A", "productinfo": "P",
                           "firstname": "F", "email": "E"}, "D")


# ----------------------------------------------------------- the response hash


def _response(**over) -> dict:
    fields = {
        "status": "success",
        "email": "owner@example.com",
        "firstname": "Deccan Dum House",
        "productinfo": "NOKVO Dine growth_12",
        "amount": "7500.00",
        "txnid": "nk1-2610-abcd",
    }
    fields.update(over)
    return fields


def test_response_hash_matches_a_hand_written_reverse_chain():
    """⚠️ REVERSED, AND THE REVERSAL IS THE EASY THING TO GET WRONG.

        SALT|status||||||udf5|udf4|udf3|udf2|udf1
            |email|firstname|productinfo|amount|txnid|key
    """
    fields = _response()
    # Ten empty fields between `status` and `email`: five reserved slots, then
    # udf5..udf1 reversed. Eleven separators — see the request-chain test.
    empties = "|" * 11
    raw = (
        f"{SALT}|success"
        f"{empties}"
        f"owner@example.com|Deccan Dum House|NOKVO Dine growth_12|"
        f"7500.00|nk1-2610-abcd|{KEY}"
    )
    assert payu.response_hash(fields) == _expect(raw)


def test_verify_accepts_a_genuine_plain_response():
    fields = _response()
    fields["hash"] = payu.response_hash(fields)
    assert payu.verify_response(fields) is True


def test_verify_accepts_an_uppercase_hash():
    """PayU's casing is not guaranteed, and a case mismatch is not a forgery."""
    fields = _response()
    fields["hash"] = payu.response_hash(fields).upper()
    assert payu.verify_response(fields) is True


@pytest.mark.parametrize("field", ["status", "amount", "txnid", "email"])
def test_verify_rejects_a_tampered_field(field):
    """The whole point. A browser can post anything; only the salt decides."""
    fields = _response()
    fields["hash"] = payu.response_hash(fields)
    fields[field] = "tampered"
    assert payu.verify_response(fields) is False


def test_verify_rejects_a_failure_dressed_as_a_success():
    """⚠️ THE ATTACK THAT MATTERS: a real failed payment, status flipped.

    It would otherwise mark a subscription active and open a kitchen on money
    that never moved.
    """
    failed = _response(status="failure")
    failed["hash"] = payu.response_hash(failed)
    failed["status"] = "success"
    assert payu.verify_response(failed) is False


def test_verify_rejects_a_missing_hash():
    assert payu.verify_response(_response()) is False


def test_verify_fails_closed_without_a_salt(monkeypatch, caplog):
    """⚠️ UNSET IS NOT "CHECKING IS OFF". See the module docstring."""
    fields = _response()
    fields["hash"] = payu.response_hash(fields)
    monkeypatch.setattr(settings, "payu_salt", "")
    with caplog.at_level("ERROR"):
        assert payu.verify_response(fields) is False
    assert "payu_salt is unset" in caplog.text


# ------------------------------------------------- the documented variants
#
# ⚠️ A VERIFIER THAT KNOWS ONLY THE PLAIN CHAIN REJECTS REAL PAYMENTS, and the
# rejection is indistinguishable from a forgery. Each of these builds its hash
# with the variant chain and asserts `verify_response` finds it.


def _variant_hash(fields, *, split=False, extra=False) -> str:
    parts = []
    if extra:
        parts.append(fields["additional_charges"])
    parts.append(SALT)
    parts.append(fields["status"])
    if split:
        parts.append(fields["splitInfo"])
    parts.extend([""] * 10)
    parts.extend(
        [
            fields["email"],
            fields["firstname"],
            fields["productinfo"],
            fields["amount"],
            fields["txnid"],
            KEY,
        ]
    )
    return _expect("|".join(parts))


def test_verify_accepts_the_additional_charges_variant():
    fields = _response(additional_charges="10.00")
    fields["hash"] = _variant_hash(fields, extra=True)
    assert payu.verify_response(fields) is True


def test_verify_accepts_the_split_info_variant():
    fields = _response(splitInfo="{}")
    fields["hash"] = _variant_hash(fields, split=True)
    assert payu.verify_response(fields) is True


def test_verify_accepts_the_combined_variant():
    fields = _response(additional_charges="10.00", splitInfo="{}")
    fields["hash"] = _variant_hash(fields, split=True, extra=True)
    assert payu.verify_response(fields) is True


def test_a_variant_hash_does_not_verify_a_tampered_variant_response():
    """Enumerating public structure must not become "accept anything"."""
    fields = _response(additional_charges="10.00", splitInfo="{}")
    fields["hash"] = _variant_hash(fields, split=True, extra=True)
    fields["amount"] = "1.00"
    assert payu.verify_response(fields) is False


# ------------------------------------------------------------ the command hash


def test_command_hash_matches_a_hand_written_chain():
    var1 = '{"authpayuid":"4030","amount":"7500.00","txnid":"nk1-2611-ef01"}'
    raw = f"{KEY}|si_transaction|{var1}|{SALT}"
    assert payu.command_hash("si_transaction", var1) == _expect(raw)


def test_command_hash_covers_the_command():
    """So a signed `verify_payment` cannot be replayed as an `si_transaction`."""
    var1 = "x"
    assert payu.command_hash("verify_payment", var1) != payu.command_hash(
        "si_transaction", var1
    )


def test_command_hash_refuses_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "")
    with pytest.raises(payu.NotConfigured):
        payu.command_hash("verify_payment", "x")


# --------------------------------------------------------------- the form


def test_checkout_params_are_self_consistent():
    """The returned hash must verify against the returned fields."""
    from datetime import date

    details = payu.si_details(
        amount_paise=750_000, start=date(2026, 10, 18), end=date(2027, 9, 18)
    )
    form = payu.checkout_params(
        txnid="nk1-2609-abcd",
        amount_paise=750_000,
        productinfo="NOKVO Dine growth_12",
        firstname="Deccan Dum House",
        email="owner@example.com",
        phone="919000000000",
        surl="https://api.example.com/return",
        furl="https://api.example.com/return",
        details=details,
    )
    assert form["hash"] == payu.request_hash(form, details)


def test_checkout_params_declare_a_standing_instruction():
    from datetime import date

    details = payu.si_details(
        amount_paise=750_000, start=date(2026, 10, 18), end=date(2027, 9, 18)
    )
    form = payu.checkout_params(
        txnid="T", amount_paise=750_000, productinfo="P", firstname="F",
        email="e@x.com", phone="919000000000", surl="s", furl="f",
        details=details,
    )
    assert form["si"] == "1"
    assert form["api_version"] == "7"
    assert form["si_details"] == details


def test_checkout_params_send_the_same_amount_string_it_hashed():
    """⚠️ ONE CONVERSION. If the form and the hash disagreed by one character
    the payment would be refused for a reason nothing logs."""
    from datetime import date

    details = payu.si_details(
        amount_paise=750_000, start=date(2026, 10, 18), end=date(2027, 9, 18)
    )
    form = payu.checkout_params(
        txnid="T", amount_paise=750_000, productinfo="P", firstname="F",
        email="e@x.com", phone="919000000000", surl="s", furl="f",
        details=details,
    )
    assert form["amount"] == "7500.00"
    assert json.loads(details)["billingAmount"] == form["amount"]


def test_checkout_params_refuse_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "")
    with pytest.raises(payu.NotConfigured):
        payu.checkout_params(
            txnid="T", amount_paise=750_000, productinfo="P", firstname="F",
            email="e@x.com", phone="919000000000", surl="s", furl="f",
            details="{}",
        )


def test_checkout_url_follows_the_mode_and_is_never_guessed(monkeypatch):
    monkeypatch.setattr(settings, "payu_mode", "test")
    assert payu.checkout_url() == "https://test.payu.in/_payment"
    monkeypatch.setattr(settings, "payu_mode", "live")
    assert payu.checkout_url() == "https://secure.payu.in/_payment"


# ------------------------------------------- what a real PayU reply looks like
#
# ⚠️ CAPTURED FROM `test.payu.in` ON 2026-09-13, NOT INVENTED. The shape below
# is what `verify_payment` actually returns for a txnid PayU has never seen, and
# an earlier `read_transaction` got it wrong: PayU reports ABSENCE AS A VALUE
# rather than by omitting the key, so a reader that only checked for the key's
# presence got a truthy dict and concluded a transaction existed.
#
# That made `BillingReconciler`'s "PayU has no record, so the debit never
# landed" branch unreachable — a charge PayU never received would have sat
# `pending` forever, re-queried every tick and never retried.

NOT_FOUND_REPLY = {
    "status": 0,
    "msg": "0 out of 1 Transactions Fetched Successfully",
    "transaction_details": {
        "nokvo-probe-0001": {"mihpayid": "Not Found", "status": "Not Found"},
    },
}

CAPTURED_REPLY = {
    "status": 1,
    "msg": "1 out of 1 Transactions Fetched Successfully",
    "transaction_details": {
        "nk1-2610-abcd": {
            "mihpayid": "403993715524582001",
            "status": "success",
            "amt": "7500.00",
            "mode": "UPI",
        },
    },
}


def test_a_not_found_transaction_reads_as_absent():
    """⚠️ THE BUG THIS PINS. `status: "Not Found"` is not a transaction."""
    assert payu.read_transaction(NOT_FOUND_REPLY, "nokvo-probe-0001") is None


def test_a_not_found_transaction_is_not_merely_truthy():
    """The failure mode, stated directly: the key IS present and IS a dict."""
    row = NOT_FOUND_REPLY["transaction_details"]["nokvo-probe-0001"]
    assert isinstance(row, dict) and row  # truthy — which is why it fooled us
    assert payu.read_transaction(NOT_FOUND_REPLY, "nokvo-probe-0001") is None


def test_a_real_transaction_is_returned():
    got = payu.read_transaction(CAPTURED_REPLY, "nk1-2610-abcd")
    assert got is not None
    assert got["mihpayid"] == "403993715524582001"
    assert got["status"] == "success"


def test_an_unasked_txnid_reads_as_absent():
    assert payu.read_transaction(CAPTURED_REPLY, "somebody-elses") is None


def test_a_reply_with_no_details_reads_as_absent():
    assert payu.read_transaction({"status": 0, "msg": "Invalid Hash."}, "x") is None


def test_not_found_is_matched_case_insensitively():
    """PayU is not consistent about casing anywhere else either."""
    reply = {"transaction_details": {"t": {"status": "NOT FOUND"}}}
    assert payu.read_transaction(reply, "t") is None

