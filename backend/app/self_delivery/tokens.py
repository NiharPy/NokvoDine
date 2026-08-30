"""The links a rider and a diner are given, and why neither is stored.

⚠️ A TOKEN IN A URL IS A BEARER CREDENTIAL. Whoever holds this link can see an
order and, for a rider's link, move it. So the database holds an HMAC of it and
never the value itself — `hash_code`, keyed with the app secret, exactly as
`login_codes.code_hash`. A leaked backup is then not also a leaked delivery.

That is a smaller claim for a six-digit login code than it is here, and the
difference is worth stating. A code is protected by an attempt limit and a ten
minute expiry, not really by its hash. These tokens are 32 random bytes —
`secrets.token_urlsafe(32)` is ~256 bits — so guessing is not a threat model and
the hash is doing the real work: it is what makes a database read useless.

⚠️ `SECRET_KEY` MUST BE SET IN THE ENVIRONMENT.
`app/core/config.py:secret_key_is_ephemeral` mints a random one per process when
it is unset. A hash written by one worker then verifies nowhere else and dies on
restart. Sign-in has the same exposure today and gets away with it because a
code lives ten minutes; a delivery link lives for hours, across replicas, and
will not. `verify` cannot detect this — a wrong key looks exactly like a wrong
token — so it is called out here and in the README rather than guarded for.
"""

from __future__ import annotations

import hmac
import secrets
from datetime import UTC, datetime, timedelta

# The one implementation, imported rather than repeated. Two HMAC helpers that
# must agree is a bug factory, and `app/identity/whatsapp.py` is where this one
# already lives with its reasoning attached.
from app.identity.whatsapp import hash_code

#: 32 bytes, URL-safe. Long enough that the expiry and the hash are the only
#: interesting parts of the design.
_TOKEN_BYTES = 32

#: How long a rider's link works for.
#:
#: Long enough to cover a shift's worth of traffic jam, short enough that a link
#: sitting in a WhatsApp history is not a standing key to somebody's dinner. A
#: run is normally finished within the hour; this is the outer bound, not the
#: expectation.
RUN_TTL = timedelta(hours=8)


def mint() -> str:
    """A fresh token. Plaintext, and it exists only in memory from here.

    Returned to the caller for the moment it takes to put in a message or a URL;
    never written anywhere, never returned by an API, never logged.
    """
    return secrets.token_urlsafe(_TOKEN_BYTES)


def fingerprint(token: str) -> str:
    """What goes in the database. HMAC-SHA256, hex, keyed with the app secret."""
    return hash_code(token)


def matches(token: str, stored_hash: str | None) -> bool:
    """Constant-time comparison. A null hash NEVER matches.

    ⚠️ THE `not stored_hash` CLAUSE IS LOAD-BEARING, for the reason
    `verify_password` spells out at length: `orders.tracking_token_hash` is
    nullable, and every order placed before this feature existed has None in it.
    Without the guard the question becomes "does HMAC(token) equal the empty
    string", which is False by luck rather than by design — and one refactor
    away from being True for something.
    """
    if not stored_hash:
        return False
    return hmac.compare_digest(fingerprint(token), stored_hash)


def expiry(*, now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + RUN_TTL


def expired(at: datetime | None, *, now: datetime | None = None) -> bool:
    """Whether a deadline has passed.

    THE TZINFO COERCION IS NOT DEFENSIVE CLUTTER, and it is the same note
    `CourierAccount.circuit_open` carries: Postgres returns an aware datetime
    for a `timestamptz` and SQLite returns a naive one, so comparing the two
    raises `TypeError`. The offline suite runs on SQLite. Without this, expiry
    works in production and explodes in tests — or, far worse, the other way
    round.
    """
    if at is None:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at <= (now or datetime.now(UTC))
