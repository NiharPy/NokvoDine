"""Enrolling a second factor, and checking one.

TOTP (RFC 6238), 30-second steps, six digits — what every authenticator app
speaks, so there is no NOKVO app to install and nothing to support.

⚠️ SIX DIGITS IS ONE IN A MILLION PER GUESS, WHICH IS NOT MUCH. Unthrottled, a
million attempts is an afternoon; and because a code stays valid for a whole
step, an attacker gets to reuse the same guess against a moving target. So
verification is rate-limited per user and the rate limit is not optional — it is
the difference between a second factor and a speed bump.

⚠️ AND A CODE IS SINGLE-USE WITHIN ITS STEP. Anything that observes one in
transit — a shoulder, a proxy, a screenshot in a support ticket — can otherwise
replay it for the remainder of the window. `last_used_step` is what closes that.

⚠️ ONE STEP OF DRIFT, NOT MORE. Phone clocks are imperfect, so ±30 seconds is
allowed. Wider windows are the common mistake: every extra step multiplies the
codes valid at any instant, which is exactly the number an attacker is guessing
against.
"""

from __future__ import annotations

import enum
import logging
import secrets
import time
from datetime import UTC, datetime, timedelta

import pyotp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.identity.whatsapp import hash_code
from app.models import MFACredential, RecoveryCode, User, UserRole

log = logging.getLogger("nokvo.mfa")

#: Roles that cannot sign in without a second factor. Owners are excluded: they
#: reach one restaurant's console, and requiring an authenticator app of every
#: restaurant owner in India would cost more sign-ins than it protects.
ENFORCED_ROLES = (UserRole.superadmin, UserRole.ultraadmin)

#: TOTP step, seconds. The universal default; changing it breaks every app.
STEP_SECONDS = 30

#: How much clock drift is forgiven, in steps, either side of now.
DRIFT_STEPS = 1

#: How many recovery codes are issued, once, at enrolment.
RECOVERY_CODES = 8

#: What the authenticator app shows above the code.
ISSUER = "NOKVO Dine"

#: How long a newly granted grace window lasts by default.
#:
#: ⚠️ SHORT ON PURPOSE. A grace window is a period in which a staff PASSWORD
#: ALONE reaches the console — it is a real weakening, accepted because the
#: alternative was worse. Two weeks is long enough to survive a broken phone and
#: a holiday, and short enough that nobody plans around it.
DEFAULT_GRACE_DAYS = 14


class Gate(str, enum.Enum):
    """What the second factor demands of this sign-in."""

    #: Not staff. Owners are out of scope entirely.
    not_required = "not_required"
    #: Enrolled. A code is required and no window changes that.
    code_required = "code_required"
    #: Not enrolled, but inside a granted window. Password alone, loudly.
    grace = "grace"
    #: Not enrolled and no window. Refused.
    blocked = "blocked"


def requires_mfa(user: User) -> bool:
    return user.role in ENFORCED_ROLES


def in_grace(user: User, *, now: datetime | None = None) -> bool:
    """Whether this account still has a password-only window open.

    ⚠️ NULL IS NOT A WINDOW. An account that was never granted grace has none,
    which is the strict reading and the one a migration cannot accidentally
    loosen.
    """
    ends = user.mfa_grace_ends_at
    if ends is None:
        return False
    # ⚠️ THE STORED VALUE MAY COME BACK NAIVE, AND COMPARING IT RAISES. The
    # column is `DateTime(timezone=True)`, but what a driver hands back is a
    # driver's decision: SQLite has no timezone type at all and returns naive
    # datetimes regardless. An unguarded comparison is then a TypeError on the
    # sign-in path — a 500 where a yes/no was wanted, and one that would not
    # reproduce on Postgres. Same trap as the one `app/discovery/market.py`
    # already hit; treat a naive value as the UTC it was written as.
    if ends.tzinfo is None:
        ends = ends.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) < ends


async def gate(
    db: AsyncSession, user: User, *, now: datetime | None = None
) -> Gate:
    """What sign-in must ask of this account.

    ⚠️ ENROLMENT BEATS GRACE, ALWAYS, AND THAT ORDER IS THE WHOLE POINT. Asking
    about the window first would let somebody who is already enrolled skip their
    code while a window happened to be open — so a lost phone would be answered
    by waiting rather than by a recovery code, and the second factor would be
    optional in practice while looking mandatory in the code.
    """
    if not requires_mfa(user):
        return Gate.not_required
    if await is_enrolled(db, user):
        return Gate.code_required
    if in_grace(user, now=now):
        return Gate.grace
    return Gate.blocked


async def grant_grace(
    db: AsyncSession, user: User, *, days: int = DEFAULT_GRACE_DAYS
) -> datetime:
    """Open a password-only window for an account that cannot enrol yet.

    ⚠️ AN ULTRAADMIN ACT, NOT A SELF-SERVICE ONE. This is how a locked-out
    colleague is let back in, so the ability to call it is the ability to reduce
    somebody else's account to one factor. `app/api/ultra.py` gates it and
    `admin_audit_log` records it.
    """
    ends = (datetime.now(UTC)) + timedelta(days=days)
    user.mfa_grace_ends_at = ends
    await db.commit()
    log.warning(
        "mfa grace granted to user %s until %s — password alone until then",
        user.id,
        ends.isoformat(),
    )
    return ends


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, username: str) -> str:
    """The `otpauth://` URI an authenticator app scans."""
    return pyotp.TOTP(secret, interval=STEP_SECONDS).provisioning_uri(
        name=username, issuer_name=ISSUER
    )


def qr_ascii(uri: str) -> str:
    """The URI as a terminal-drawable QR code.

    ⚠️ ASCII RATHER THAN AN IMAGE FILE, because the secret must not touch disk.
    `app/flow_keys.py` makes the same choice for the same reason: a key written
    to a file beside the repository reaches a backup, a laptop and eventually a
    screenshot.
    """
    import io

    import qrcode

    code = qrcode.QRCode(border=1)
    code.add_data(uri)
    buffer = io.StringIO()
    code.print_ascii(out=buffer, invert=True)
    return buffer.getvalue()


async def enrol(
    db: AsyncSession, user: User, *, confirmed: bool = False
) -> tuple[str, list[str]]:
    """Give this user a fresh secret and a fresh set of recovery codes.

    ⚠️ REPLACES ANY EXISTING ENROLMENT. Two live secrets for one account would
    mean revoking a lost phone did not revoke anything, so a re-enrol invalidates
    what came before — including every unused recovery code.

    Returns the plaintext secret and codes. They exist here, in memory, for the
    moment it takes to show them once. Nothing stores them in this form.
    """
    if not crypto.configured():
        raise RuntimeError(
            "whatsapp_credentials_key is unset — refusing to store a TOTP "
            "secret in the clear."
        )

    existing = await db.scalar(
        select(MFACredential).where(MFACredential.user_id == user.id)
    )
    if existing is not None:
        await db.delete(existing)
        await db.flush()

    for old in (
        await db.execute(
            select(RecoveryCode).where(RecoveryCode.user_id == user.id)
        )
    ).scalars():
        await db.delete(old)

    secret = new_secret()
    db.add(
        MFACredential(
            user_id=user.id,
            secret_encrypted=crypto.encrypt(secret),
            # The CLI proves the code before it prints anything, so an
            # out-of-band enrolment is confirmed on creation. The web path
            # leaves this null until a code is typed back.
            confirmed_at=_now() if confirmed else None,
        )
    )

    codes = [_recovery_code() for _ in range(RECOVERY_CODES)]
    for code in codes:
        # ⚠️ HASHED IN THE NORMALISED FORM, WHICH IS THE ONLY FORM `verify`
        # EVER SEES. Hashing the printed "ABCDE-FGHJK" instead would make every
        # recovery code permanently unusable — the hyphen is a reading aid, not
        # part of the secret, and the one place both sides agree on that is
        # `_normalise`.
        db.add(RecoveryCode(user_id=user.id, code_hash=hash_code(_normalise(code))))

    await db.commit()
    log.info("mfa enrolled for user %s", user.id)
    return secret, codes


async def verify(db: AsyncSession, user: User, code: str) -> bool:
    """Check a six-digit code, or a recovery code. Consumes what it accepts."""
    cleaned = _normalise(code)
    if not cleaned:
        return False

    credential = await db.scalar(
        select(MFACredential).where(MFACredential.user_id == user.id)
    )
    if credential is None:
        return False

    if len(cleaned) == 6 and cleaned.isdigit():
        return await _verify_totp(db, credential, cleaned)
    return await _verify_recovery(db, user, cleaned)


async def _verify_totp(
    db: AsyncSession, credential: MFACredential, code: str
) -> bool:
    try:
        secret = crypto.decrypt(credential.secret_encrypted)
    except Exception:  # noqa: BLE001 — an unreadable secret is a failed check
        log.exception("could not decrypt a TOTP secret")
        return False

    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    now = int(time.time())
    step = now // STEP_SECONDS

    # ⚠️ THE REPLAY CHECK COMES FIRST. Verifying and then noticing the step was
    # already spent would accept the code before rejecting it, which on a fast
    # path is a race worth not having.
    for offset in range(-DRIFT_STEPS, DRIFT_STEPS + 1):
        candidate = step + offset
        if credential.last_used_step is not None and candidate <= credential.last_used_step:
            continue
        if totp.verify(code, for_time=now + offset * STEP_SECONDS, valid_window=0):
            credential.last_used_step = candidate
            if credential.confirmed_at is None:
                credential.confirmed_at = _now()
            await db.commit()
            return True
    return False


async def _verify_recovery(db: AsyncSession, user: User, code: str) -> bool:
    hashed = hash_code(code)
    row = await db.scalar(
        select(RecoveryCode).where(
            RecoveryCode.user_id == user.id,
            RecoveryCode.code_hash == hashed,
            RecoveryCode.used_at.is_(None),
        )
    )
    if row is None:
        return False

    # ⚠️ SPENT BEFORE THE CALLER IS TOLD IT WORKED. A recovery code that
    # survives its own use is a permanent MFA bypass.
    row.used_at = _now()
    await db.commit()
    log.warning("user %s signed in with a recovery code", user.id)
    return True


async def is_enrolled(db: AsyncSession, user: User) -> bool:
    credential = await db.scalar(
        select(MFACredential).where(
            MFACredential.user_id == user.id,
            MFACredential.confirmed_at.is_not(None),
        )
    )
    return credential is not None


def _normalise(code: str | None) -> str:
    """The canonical form of a typed code, for hashing and for comparing.

    ⚠️ BOTH SIDES MUST USE THIS. A recovery code is printed grouped, read aloud
    down a phone line and typed back by somebody already locked out — with the
    hyphen, without it, in lower case. Every one of those is the same secret.
    Storing one form and checking another is a silent failure that only shows
    up on the day the codes are actually needed.
    """
    return "".join(ch for ch in (code or "") if ch.isalnum()).upper()


def _recovery_code() -> str:
    """Ten crockford-ish characters, grouped for reading aloud."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0, 1
    raw = "".join(secrets.choice(alphabet) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)
