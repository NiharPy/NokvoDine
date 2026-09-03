"""Session tokens.

README §76. There is no password anywhere in this system any more — staff
sign in with Google and a TOTP code, owners with a WhatsApp one-time code.
What lives here is JWTs: the session cookie's token, and the short-lived
pending token a Google sign-in that still owes MFA carries between its two
requests.
"""

from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import settings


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
# owes a TOTP code cannot be answered with a plain 428 that has the browser
# resubmit everything. This token is what the second request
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
