"""A staff account's second factor.

⚠️ THE SECRET IS ENCRYPTED AT REST, WITH THE SAME KEY THAT PROTECTS TENANT
PROVIDER CREDENTIALS. A TOTP secret is not a password hash — it is a shared
symmetric key, and anyone holding it can mint valid codes forever without
leaving a trace. So it cannot sit in the clear beside the account it protects,
which would make a database read equivalent to a full bypass of the second
factor. `app/core/crypto.py` already owns this problem for WhatsApp tokens.

⚠️ RECOVERY CODES ARE HASHED, NOT ENCRYPTED, AND THE DIFFERENCE MATTERS. The
secret must be READ BACK to verify a code, so it has to be reversible. A
recovery code never needs reading back — it only needs comparing — so it is
hashed like a password, and a database read yields nothing usable. Two secrets
in one table with two different protections, because they answer two different
questions.

⚠️ SINGLE-USE, ENFORCED BY DELETION. A recovery code that survives its own use
is a permanent password that bypasses MFA, which is the opposite of the point.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class MFACredential(Base):
    """One enrolled authenticator, for one user."""

    __tablename__ = "mfa_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: One per user. ⚠️ UNIQUE, so a second enrolment REPLACES rather than
    #: accumulates — two live secrets for one account would mean revoking a lost
    #: phone did not actually revoke anything.
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )

    #: The TOTP shared secret, Fernet-encrypted. Never logged, never returned by
    #: any route, printed exactly once by `python -m app.mfa enrol`.
    secret_encrypted: Mapped[str] = mapped_column(String(512))

    #: ⚠️ ENROLMENT IS NOT COMPLETE UNTIL A CODE IS PROVEN. `confirmed_at` is
    #: stamped only after the user types a code the secret generates — otherwise
    #: a mistyped QR scan produces an account that is locked out of itself, with
    #: a credential row that looks perfectly healthy.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: ⚠️ THE LAST CODE ACCEPTED, TO REFUSE A REPLAY. A TOTP code is valid for a
    #: whole 30-second step, so one observed in transit can be used again inside
    #: that window. Remembering the last one spent is what makes it single-use.
    last_used_step: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class RecoveryCode(Base):
    """One single-use way back in when the phone is gone."""

    __tablename__ = "mfa_recovery_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )

    #: HMAC of the code, keyed with `SECRET_KEY` — the same helper login codes
    #: and rider tokens use. A leaked backup is then not a set of live bypasses.
    code_hash: Mapped[str] = mapped_column(String(64), index=True)

    #: Kept rather than deleted, so "this account has burned four of its eight
    #: codes" is answerable. `used_at` being set is what makes it dead.
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    @property
    def spent(self) -> bool:
        return self.used_at is not None
