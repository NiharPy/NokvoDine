"""The thin check before the slow one.

⚠️ THESE TESTS PIN A DELIBERATELY WEAK VALIDATOR. Indian account numbers have
no national format and no checksum, so anything asserted beyond "digits,
plausible length" would be invented — and an invented rule refuses a real
restaurant. The authority is Cashfree's penny-drop, which is why a vendor comes
back `IN_BANK_VALIDATION` rather than `ACTIVE`. What follows is only the part
that can be known without asking a bank.
"""

import pytest

from app.kyc.bank import (
    InvalidBankDetails,
    bank_of,
    normalise_account,
    validate_account,
    validate_ifsc,
)


# ------------------------------------------------------------------- IFSC


@pytest.mark.parametrize("raw", [
    "YESB0000262",
    "yesb0000262",          # lower case off a cheque leaf
    " HDFC0001234 ",        # copy-paste whitespace
    "SBIN0ABC123",          # branch codes may be alphanumeric
])
def test_a_real_ifsc_is_accepted(raw):
    assert validate_ifsc(raw) == raw.strip().upper()


def test_the_reserved_fifth_character_is_named_when_wrong():
    """A 1 where the 0 belongs is the commonest mis-read, so say so."""
    with pytest.raises(InvalidBankDetails) as raised:
        validate_ifsc("YESB1000262")
    assert "fifth character" in str(raised.value)


@pytest.mark.parametrize("raw,expected", [
    ("YESB000026", "11 characters"),      # too short
    ("YESB00002622", "11 characters"),    # too long
    ("YE5B0000262", "shape"),             # digit in the bank code
])
def test_a_bad_ifsc_is_refused_with_the_specific_reason(raw, expected):
    with pytest.raises(InvalidBankDetails) as raised:
        validate_ifsc(raw)
    assert expected in str(raised.value)


def test_bank_of_reads_the_code_without_naming_the_bank():
    """A bank-name table goes stale after a merger and then lies confidently."""
    assert bank_of("yesb0000262") == "YESB"


# --------------------------------------------------------- account numbers


@pytest.mark.parametrize("raw", [
    "026291800001191",
    "0262 9180 0001 191",   # passbooks group the digits
    "0262-9180-0001-191",
    "123456789",            # 9, the short end of the observed range
    "123456789012345678",   # 18, the long end
])
def test_a_plausible_account_number_is_accepted(raw):
    assert validate_account(raw) == "".join(c for c in raw if c.isdigit())


def test_leading_zeros_survive():
    """⚠️ THEY ARE SIGNIFICANT AT SEVERAL BANKS. A number silently shortened by
    one character settles into somebody else's account."""
    assert validate_account("000123456789") == "000123456789"
    assert normalise_account("0001 2345 6789") == "000123456789"


@pytest.mark.parametrize("raw,expected", [
    ("12345678", "9 to 18"),
    ("1234567890123456789", "9 to 18"),
    ("ABC123456789", "digits only"),
    ("", "required"),
])
def test_an_impossible_account_number_is_refused(raw, expected):
    with pytest.raises(InvalidBankDetails) as raised:
        validate_account(raw)
    assert expected in str(raised.value)


def test_nothing_here_claims_a_checksum():
    """⚠️ THE POINT OF THE MODULE, PINNED.

    There is no check digit in an Indian account number. Two accounts differing
    by one digit are both valid shapes, and only a penny-drop can tell them
    apart — so this must accept the transposition rather than pretend to catch
    it. A future 'improvement' adding a guessed checksum breaks this test, which
    is the intent.
    """
    assert validate_account("026291800001191") == "026291800001191"
    assert validate_account("026291800001911") == "026291800001911"
