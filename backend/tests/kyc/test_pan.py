"""Validating a business PAN.

⚠️ AND WHY THIS IS DELIBERATELY WEAKER THAN `test_gstin.py`. A GSTIN carries a
SPECIFIED check digit, so a transposition is detectable and is refused. A PAN's
tenth character is also a check letter, but its algorithm has never been
published — every implementation in circulation is reverse-engineered and they
disagree on real numbers. Enforcing a guessed checksum would refuse a valid PAN
and block a real restaurant, so shape is the whole of what is asserted here.

The real check on a PAN is the GSTIN, which embeds it. That pair is tested at
the schema boundary in `tests/api/test_restaurant_identity.py`.
"""

from __future__ import annotations

import pytest

from app.invoicing.gstin import pan_of
from app.kyc.pan import InvalidPAN, gstin_agrees, normalise, validate

#: Real-shaped PANs, one per holder type that matters here.
VALID = ["AAACA0000A", "AAAFA1234B", "ABCPD5678E"]


@pytest.mark.parametrize("value", VALID)
def test_a_real_pan_is_accepted(value):
    assert validate(value) == value


def test_spaces_and_case_are_how_people_read_these_off_a_card():
    assert validate("  aaaca 0000 a ") == "AAACA0000A"
    assert normalise(" aaa ") == "AAA"


def test_the_length_is_named_rather_than_just_refused():
    """An operator retyping ten characters needs to know which rule they broke."""
    with pytest.raises(InvalidPAN, match="10 characters; this one has 9"):
        validate("AAACA0000")


@pytest.mark.parametrize(
    "value",
    [
        "AAAC10000A",  # a digit in the letter block
        "AAACA000AA",  # a letter in the digit block
        "AAACA00000",  # no trailing letter
        "aaaca0000!",  # punctuation
    ],
)
def test_the_wrong_shape_is_refused(value):
    with pytest.raises(InvalidPAN, match="shape of a PAN"):
        validate(value)


def test_an_individuals_pan_is_accepted_as_a_business_pan():
    """⚠️ THE MAJORITY CASE, NOT AN EDGE ONE.

    The fourth character is the holder type and 'P' means an individual, which
    reads wrong under a field called "business PAN" and is not wrong: a sole
    proprietorship has no PAN of its own, so the proprietor's personal PAN IS
    the business's. Refusing 'P' would reject most kitchens on this platform.
    """
    assert validate("ABCPD5678E") == "ABCPD5678E"


# ------------------------------------------------------------- against a GSTIN


def test_a_gstin_carries_the_holders_pan():
    assert pan_of("27AAPFU0939F1ZV") == "AAPFU0939F"


def test_a_matching_pair_agrees():
    assert gstin_agrees("AAPFU0939F", "27AAPFU0939F1ZV")


def test_a_lowercased_pan_still_agrees():
    """Normalised on both sides — a rep who typed one in lower case has not
    made a mistake worth a 422."""
    assert gstin_agrees("  aapfu0939f ", "27AAPFU0939F1ZV")


def test_a_different_pan_does_not_agree():
    """⚠️ THE ONLY REAL VERIFICATION EITHER NUMBER GETS FROM THE OTHER.

    Both end up on a tax invoice, and this is the one check that can catch a
    mistyped character in either without asking anybody.
    """
    assert not gstin_agrees("AAACA0000A", "27AAPFU0939F1ZV")


def test_the_same_pan_under_two_state_codes_still_agrees():
    """One business, two registrations. The PAN does not change with the state,
    so neither does the answer."""
    assert gstin_agrees("AAPFU0939F", "27AAPFU0939F1ZV")
    assert gstin_agrees("AAPFU0939F", "36AAPFU0939F1ZW")
