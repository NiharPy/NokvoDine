"""Password hashing and session tokens.

Passwords are argon2id. Sessions are JWTs carried in an httpOnly cookie.
"""

from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings

_hasher = PasswordHasher()

# Verified against when no user matches, so a bad username and a bad password
# take about the same time. Without this, response latency leaks which
# usernames exist.
_DUMMY_HASH = _hasher.hash("nokvo-timing-equalizer")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Whether this password opens this account. A null hash NEVER does.

    THE `and password_hash` IS LOAD-BEARING, and it is the whole reason this
    function is not two lines. `_DUMMY_HASH` is a real argon2 hash of a string
    written a few lines above in a public repository, so without that clause a
    null hash means "the password `nokvo-timing-equalizer` works here".

    That was harmless while every row had a hash — `login()` only ever passed
    None for a user that did not exist, and its assert turned the impossible
    case into a 500. It stopped being harmless the moment `users.password_hash`
    became nullable for Facebook accounts: those rows DO exist, and every one
    of them would have been openable with a password anyone could read off
    GitHub.

    The verify still runs against the dummy, because the timing property it was
    written for is unchanged: a caller must not be able to tell a missing
    account from a wrong password by how long the answer took.
    """
    try:
        matched = _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return matched and password_hash is not None


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def create_session_token(user_id: int) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.session_ttl_minutes),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def read_session_token(token: str) -> int | None:
    """Return the user id, or None if the token is missing, bad, or expired."""
    try:
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.jwt_algorithm]
        )
        return int(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        return None


# ---------------------------------------------------------- the MFA pending token
#
# README §74. Google's authorization code is single-use and already spent by
# the time somebody reaches for their phone, so a Google sign-in that still
# owes a TOTP code cannot be answered the way the password form is — by
# resubmitting everything on a 428. This token is what the second request
# carries instead: proof that IDENTITY was already established, without
# granting a session before the SECOND factor is.
#
# ⚠️ NOT `create_session_token` WITH A SHORT `exp`. Two things make this
# un-mistakable for a session rather than merely short-lived:
#
#   * it carries `uid`, never `sub` — `read_session_token` above reads
#     `payload["sub"]` inside a `try` that catches `KeyError`, so this token
#     presented as the session cookie is refused BY CONSTRUCTION, not by a
#     check somebody could forget to add or later delete;
#   * it carries its own `aud`, the same rule `app/kyc/staging.py` and
#     `app/platform_bot/links.py` already set — `jwt.decode(..., audience=…)`
#     makes PyJWT itself refuse a token that lacks a matching claim, so a real
#     session token (which has no `aud` at all) cannot be replayed here either.
MFA_PENDING_AUDIENCE = "nokvo.mfa_pending"

#: Long enough to type six digits from an authenticator app; short enough that
#: a pending token copied out of a network log is worthless minutes later.
MFA_PENDING_TTL = timedelta(minutes=3)


def create_mfa_pending_token(user_id: int) -> str:
    now = datetime.now(UTC)
    payload = {
        "uid": user_id,
        "aud": MFA_PENDING_AUDIENCE,
        "iat": now,
        "exp": now + MFA_PENDING_TTL,
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def read_mfa_pending_token(token: str) -> int | None:
    """Return the user id an identity check already vouched for, or None."""
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
            audience=MFA_PENDING_AUDIENCE,
        )
        return int(payload["uid"])
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        return None
