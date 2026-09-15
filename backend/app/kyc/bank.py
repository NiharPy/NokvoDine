"""Is this a real bank account to settle a restaurant's takings into?

An IFSC is eleven characters and the layout carries meaning:

    Y E S B 0 0 0 0 2 6 2
    ^^^^^^^ ^ ^^^^^^^^^^^
    |       | branch code — digits or letters, assigned by the bank
    |       always zero, reserved by RBI
    bank code

⚠️ **SHAPE ONLY, AND MUCH LESS THAN THAT FOR THE ACCOUNT NUMBER.** There is no
checksum in either. Indian account numbers have no national format at all —
length, and whether leading zeros are significant, are the individual bank's
business, and they range from 9 to 18 digits. Anything this module claimed
beyond "digits, plausible length" would be invented, and inventing a rule here
refuses a real restaurant at the one moment a rep is standing in their kitchen.
Same posture as `app/kyc/pan.py`, for the same reason.

**WHAT ACTUALLY CATCHES A TYPO IS CASHFREE'S PENNY-DROP.** `create_vendor` sends
`verify_account: True`, and a vendor comes back `IN_BANK_VALIDATION` rather than
`ACTIVE` while a real deposit is attempted against the real account. That is a
check no regex can do, and it is the reason this module is deliberately thin:
its job is to catch the obvious before a slow network call, not to be the
authority. The authority is the bank.

⚠️ AND THE COST OF BEING WRONG HERE IS NOT A FAILED FORM. It is a restaurant's
takings settling into a stranger's account, discovered at settlement. That is
why `validate` refuses rather than normalises away anything it does not
understand, and why `app/billing/cashfree.py:vendor_ready` reads the live status
instead of trusting that a row was once created.
"""

from __future__ import annotations

import re

#: Four letters, a reserved zero, then six of either. RBI's published format.
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")

#: Digits only. The bounds are the observed range across Indian banks, not a
#: rule — see the module docstring on why nothing tighter is asserted.
_ACCOUNT = re.compile(r"^[0-9]{9,18}$")


class InvalidBankDetails(ValueError):
    """The account cannot be settled to. The message is shown to an operator."""


def normalise_ifsc(raw: str) -> str:
    """Trim and upper-case. People read these off a cheque leaf."""
    return "".join(raw.split()).upper()


def normalise_account(raw: str) -> str:
    """Strip spaces and hyphens, which is how passbooks group the digits.

    ⚠️ LEADING ZEROS ARE KEPT. They are significant at several banks, and a
    number silently shortened by one character settles somewhere else.
    """
    return re.sub(r"[\s-]", "", raw)


def validate_ifsc(raw: str) -> str:
    """Return the normalised IFSC, or raise `InvalidBankDetails` saying why."""
    value = normalise_ifsc(raw)

    if len(value) != 11:
        raise InvalidBankDetails(
            f"An IFSC is 11 characters; this one has {len(value)}."
        )
    if value[4] != "0":
        raise InvalidBankDetails(
            "The fifth character of an IFSC is always 0 — this one is "
            f"{value[4]!r}. Check it against the cheque leaf."
        )
    if not _IFSC.match(value):
        raise InvalidBankDetails(
            "That is not the shape of an IFSC — four letters, a zero, then six "
            "letters or digits, like YESB0000262."
        )
    return value


def validate_account(raw: str) -> str:
    """Return the normalised account number, or raise saying why."""
    value = normalise_account(raw)

    if not value:
        raise InvalidBankDetails("An account number is required.")
    if not value.isdigit():
        raise InvalidBankDetails(
            "An account number is digits only — remove any letters or symbols."
        )
    if not _ACCOUNT.match(value):
        raise InvalidBankDetails(
            f"An Indian account number is 9 to 18 digits; this one has "
            f"{len(value)}."
        )
    return value


def bank_of(ifsc: str) -> str:
    """The four-letter bank code. Useful for showing an operator what they typed.

    Not a lookup and deliberately not one: a bank-name table is a thing that
    goes stale after a merger and then confidently names the wrong bank.
    """
    return normalise_ifsc(ifsc)[:4]
