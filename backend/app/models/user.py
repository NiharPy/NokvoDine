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

    THREE VALUES NOW, AND THE THIRD EARNED IT. This said "two values, not
    three" and warned that a tier "with nothing behind it is a lie the type
    system tells" — a level that reads as a permission while granting what the
    one below it grants. It also predicted the cost of adding one: none.
    `native_enum=False` renders this as VARCHAR with no CHECK constraint, so
    `ultraadmin` needed no migration, exactly as written.

    It is not a lie because it grants something `superadmin` cannot do:

        create and disable superadmin accounts
        read every restaurant at full depth, across tenants
        read the audit log of what other staff did

    A superadmin operates the platform. An ultraadmin decides who may.
    """

    owner = "owner"
    superadmin = "superadmin"
    ultraadmin = "ultraadmin"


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

    # ---------------------------------------------------------------- google
    #
    # README §74. NOKVO staff sign in with Google; owners never do.
    #
    # `google_sub` is Google's `sub` claim: stable, never reused, and scoped to
    # OUR OAuth client — the same three properties that make
    # `facebook_user_id` safe to match on. UNIQUE because it is the lookup key
    # on every staff sign-in after the first.
    google_sub: Mapped[str | None] = mapped_column(
        String(255), unique=True, index=True, nullable=True
    )

    # ⚠️ THE EMAIL PROVISIONS ONCE AND IS NEVER THE LOGIN KEY AFTER THAT. An
    # ultraadmin sets it with `python -m app.promote --google-email`; the first
    # Google sign-in that matches it binds `google_sub`, and every sign-in
    # after that matches the sub instead. Matching on the email forever would
    # mean a Workspace address reassigned to a new hire silently inherits the
    # old holder's console access.
    #
    # 320 characters is the addr-spec maximum (64 local + @ + 255 domain).
    google_email: Mapped[str | None] = mapped_column(
        String(320), unique=True, index=True, nullable=True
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
        """Whether this account may act across all restaurants.

        ⚠️ TRUE FOR ULTRAADMIN TOO, AND THAT IS NOT A LOOSENING. `ultraadmin`
        sits ABOVE `superadmin`, so an ultraadmin that failed this check would
        be refused by `require_superadmin`, by `login`, and by the console's own
        gate — a tier that grants strictly more would have granted nothing at
        all, and the first symptom would have been a locked-out account rather
        than an error.

        Read it as "is staff", which is the question every caller is actually
        asking. `is_ultraadmin` below is the narrower one, for the two things
        only an ultraadmin may do.
        """
        return self.role in (UserRole.superadmin, UserRole.ultraadmin)

    @property
    def is_ultraadmin(self) -> bool:
        """Whether this account may decide WHO operates the platform.

        The narrow gate: creating and disabling superadmins, reading every
        tenant at full depth, reading other staff's audit trail.
        """
        return self.role is UserRole.ultraadmin

    @property
    def facebook_linked(self) -> bool:
        return self.facebook_user_id is not None

    @property
    def google_bound(self) -> bool:
        return self.google_sub is not None

    @property
    def has_password(self) -> bool:
        """Whether this account can be signed into without Facebook.

        Read before unlinking, because an account with neither proof left is
        one nobody can ever sign into again — including the operator who would
        have to fix it.
        """
        return bool(self.password_hash)

    #: Until when this account may sign in with a password alone.
    #:
    #: ⚠️ NULL MEANS NO GRACE, WHICH IS THE STRICT READING. An unenrolled staff
    #: account with a null here cannot sign in at all once enforcement is live —
    #: so nothing accidentally grants a window, and a migration that set a
    #: helpful default would have quietly opened one on every staff account.
    #:
    #: ⚠️ IT IS IGNORED ENTIRELY ONCE THE ACCOUNT IS ENROLLED. Grace answers
    #: "you have not set this up yet", never "you may skip it today" — otherwise
    #: an enrolled person who lost their phone could wait for a window instead
    #: of using a recovery code, and the second factor would be optional in
    #: practice while looking mandatory in the code.
    mfa_grace_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
