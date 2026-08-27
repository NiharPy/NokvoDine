"""Console user.

Names are stored lowercase so "Harish" and "harish" can't become two accounts.

`restaurant_id` is nullable, and a fresh account has none until somebody
attaches it. Signup does not ask, and — since 2026-08-26 — no longer guesses:
see `app/api/auth.py:signup`. Every tenant-scoped query must handle the null
rather than assume it.

`role` is the ONLY authorisation axis in the system. Tenancy answers "which
restaurant", never "may you"; before this column there was no way to express
the second question at all, so every authenticated account was equal.

`password_hash` and `facebook_user_id` are two proofs of ONE claim — that the
person at the keyboard is this row. Either may be absent and at least one
should be present; neither implies anything about `role` or `restaurant_id`.
See `app/identity/facebook.py`, and `app/api/auth.py` for the rule that an
account is only ever matched by the id, never by a name that resembles one.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UserRole(str, enum.Enum):
    """Who this account is, not what it owns.

    TWO VALUES, NOT THREE. A `staff` tier with nothing behind it is a lie the
    type system tells: it would read as a real permission level while granting
    exactly what `owner` grants. `native_enum=False` renders this as VARCHAR
    with no CHECK constraint, so adding one later is a one-line change and NO
    migration — there is no cost to waiting until something actually needs it.
    """

    owner = "owner"
    superadmin = "superadmin"


def normalize_name(name: str) -> str:
    return name.strip().lower()


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)

    # NULLABLE SINCE FACEBOOK LOGIN. An account created by signing in with
    # Facebook has no password at all, and storing an unusable placeholder
    # instead would be worse than null in the one way that counts: null cannot
    # be guessed. `verify_password` refuses a null hash outright rather than
    # letting its timing-equaliser stand in for one — see the note there, which
    # is the exact hole this column would otherwise have opened.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # The APP-SCOPED id Meta reports for this person, for NOKVO's app only.
    #
    # UNIQUE because it is the lookup key on every Facebook sign-in: two rows
    # carrying one id would mean whichever was found first got the session.
    # Nullable because password accounts predate this and never acquire one
    # unless somebody links it deliberately.
    facebook_user_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )

    # Indexed because "list the superadmins" is a question an operator asks
    # during an incident, and it should not scan every console account.
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", native_enum=False),
        default=UserRole.owner,
        server_default=UserRole.owner.value,
        nullable=False,
        index=True,
    )

    @property
    def is_superadmin(self) -> bool:
        return self.role is UserRole.superadmin

    @property
    def facebook_linked(self) -> bool:
        return self.facebook_user_id is not None

    @property
    def has_password(self) -> bool:
        """Whether this account can be signed into without Facebook.

        Read before unlinking, because an account with neither proof left is
        one nobody can ever sign into again — including the operator who would
        have to fix it.
        """
        return bool(self.password_hash)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
