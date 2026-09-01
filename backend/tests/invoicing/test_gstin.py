"""Validating a GSTIN.

⚠️ WHY THE CHECKSUM MATTERS MORE HERE THAN A FORMAT CHECK USUALLY DOES. The
number is printed on a tax document. A transposed digit does not produce an
invalid number — it produces a DIFFERENT VALID ONE, naming a real taxpayer who
has no idea their registration is on somebody's dinner bill. The check digit is
what catches that, and it is the reason this is not a regex.
"""

from __future__ import annotations

import pytest

from app.invoicing.gstin import InvalidGSTIN, checksum, normalise, state_code, validate

#: Published, real-shaped GSTINs whose check digits are correct.
VALID = ["27AAPFU0939F1ZV", "29AAGCB7383J1Z4", "36AAPFU0939F1ZW"]


@pytest.mark.parametrize("value", VALID)
def test_a_real_gstin_is_accepted(value):
    assert validate(value) == value


@pytest.mark.parametrize("value", VALID)
def test_the_checksum_reproduces_the_last_character(value):
    assert checksum(value[:14]) == value[14]


def test_spaces_and_case_are_how_people_actually_paste_these():
    assert validate(" 27aapfu0939f1zv ") == "27AAPFU0939F1ZV"


def test_a_transposition_is_refused():
    """⚠️ THE ONE THAT REACHES A PRINTED DOCUMENT IF IT IS MISSED."""
    swapped = "27AAPFU9039F1ZV"  # 0939 -> 9039

    with pytest.raises(InvalidGSTIN) as caught:
        validate(swapped)
    assert "check out" in str(caught.value)


def test_a_wrong_check_digit_is_refused():
    with pytest.raises(InvalidGSTIN):
        validate("27AAPFU0939F1ZX")


@pytest.mark.parametrize(
    "value, expected",
    [
        ("27AAPFU0939F1Z", "15 characters"),
        ("27AAPFU0939F1ZVV", "15 characters"),
        ("2AAAPFU0939F1ZV", "shape"),
        ("99AAPFU0939F1ZV", "state code"),
        ("", "15 characters"),
    ],
)
def test_the_message_names_the_specific_failure(value, expected):
    """An operator retyping a 15-character string needs to know WHICH part they
    got wrong; "invalid GSTIN" sends them back to the start."""
    with pytest.raises(InvalidGSTIN) as caught:
        validate(value)
    assert expected in str(caught.value)


def test_nothing_is_ever_corrected():
    """⚠️ A NEAR-MISS IS REFUSED, NOT REPAIRED. Silently "fixing" a checksum
    would invent a registration number — the same rule
    `app/taste/vocabulary.py` states for concepts, and strictest here."""
    with pytest.raises(InvalidGSTIN):
        validate("27AAPFU0939F1ZA")


def test_the_state_code_is_the_first_two_digits():
    assert state_code("36AAPFU0939F1ZW") == "36"
    assert state_code(" 36aapfu0939f1z6 ") == "36"


def test_normalise_does_not_validate():
    """Separate jobs: one prepares a string, the other judges it. A normaliser
    that also refused things would be called in places that only wanted to
    tidy."""
    assert normalise(" nonsense ") == "NONSENSE"
