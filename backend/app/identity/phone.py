"""The one place a phone number becomes canonical.

WHY THIS FILE EXISTS, IN ONE QUERY. On 2026-08-28 the production database held
two restaurants owned by the same human:

    id 97  owner_phone = '917569672503'
    id 98  owner_phone = '7569672503'

Both passed `app/schemas/admin.py`'s validator, which asked only for 8-15
digits and got them. The consequence was not cosmetic: sign-in matched
`owner_phone` against the digits the caller typed, so the SAME person reached a
different restaurant — or none at all — depending on whether they happened to
type their country code. A login that depends on how you write your own number
is not a login.

E.164 WITHOUT THE '+', because that is what the rest of the system already
speaks: `restaurants.whatsapp_phone` carries the same shape, `wa.me/<number>`
links are built straight from it, and Meta's `to` field wants exactly this.
`to_e164` is therefore the only function permitted to decide what a number
means, and everything that stores or looks up a number goes through it.

THE COUNTRY CODE IS A GUESS, AND IT IS NAMED. A bare ten-digit number is
ambiguous in principle; in practice every NOKVO restaurant is in India, which
is also why `app/orders/admission.py` defaults to Asia/Kolkata and prices are
paise. `settings.default_country_code` holds the assumption in one place so
that the first non-Indian deployment changes a setting rather than hunting for
this reasoning inline.
"""

from __future__ import annotations

from app.core.config import settings

#: Longest E.164 number, country code included. Meta rejects anything longer.
MAX_E164 = 15

#: Shortest thing worth treating as a phone number at all. Below this a caller
#: is typing, not finished.
MIN_NATIONAL = 6

#: How many digits a number has when written WITHOUT its country code, in the
#: country `settings.default_country_code` names. Ten for India — mobiles and
#: STD-prefixed landlines alike.
#:
#: THIS IS THE WHOLE DISAMBIGUATION. Anything this length or shorter is
#: national and gets the country code; anything longer already carries one and
#: is left exactly as it is. Without the upper half, '14085551234' — a US
#: number, complete — would be read as national and become '9114085551234'.
#: Moves together with `default_country_code`, never independently.
NATIONAL_DIGITS = 10


def digits(raw: str | None) -> str:
    """Everything that is not a digit, removed.

    People write their own number with spaces, brackets, a leading '+', a
    hyphen the phone's own contact card put there. Refusing that would be
    correct and useless.
    """
    return "".join(c for c in str(raw or "") if c.isdigit())


def to_e164(raw: str | None, *, default_country_code: str | None = None) -> str:
    """Canonical digits, country code included, no '+'. '' when unusable.

    The rules, in the order they fire:

      * `00` prefix is the international access code some phones insert. It is
        not part of the number and is dropped.
      * more than `NATIONAL_DIGITS` means the number already carries a country
        code and is left exactly alone. Prepending to `917569672503` would
        produce `91917569672503`, which is this function's own bug arriving
        from the other side, and to `14085551234` would mangle a complete US
        number.
      * anything shorter is national, and gets the default country code.

    Returns '' rather than raising. Callers here are a login form and a
    migration, and neither is improved by an exception — the login form must
    answer identically for a nonsense number, and the migration must leave a
    row it cannot understand exactly as it found it.
    """
    cc = (default_country_code or settings.default_country_code or "").strip()
    number = digits(raw)

    if number.startswith("00"):
        number = number[2:]

    if len(number) < MIN_NATIONAL or len(number) > MAX_E164:
        return ""

    if len(number) > NATIONAL_DIGITS or not cc:
        return number

    combined = cc + number
    return combined if len(combined) <= MAX_E164 else number


def candidates(raw: str | None) -> tuple[str, ...]:
    """Every stored form that could be this same human, most canonical first.

    READ PATHS USE THIS, WRITE PATHS USE `to_e164`. New rows are canonical
    because the schema validator makes them so, but rows written before
    2026-08-28 are in whatever shape the rep typed, and an owner locked out of
    their console is not an acceptable price for our tidiness. Matching a small
    explicit set costs one indexed `IN` and covers both.

    This is a compatibility shim with a job that ends. Once
    `f4a9c1e2d7b8_canonical_owner_phone` has run everywhere and no legacy row
    survives, callers can collapse back to `to_e164` alone.
    """
    canonical = to_e164(raw)
    if not canonical:
        return ()

    forms = [canonical]

    cc = (settings.default_country_code or "").strip()
    if cc and canonical.startswith(cc):
        national = canonical[len(cc) :]
        if len(national) >= MIN_NATIONAL:
            forms.append(national)

    # What the caller literally typed, when it is neither of the above — a row
    # stored with a leading zero, say.
    typed = digits(raw)
    if typed and typed not in forms:
        forms.append(typed)

    return tuple(forms)
