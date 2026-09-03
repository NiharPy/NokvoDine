"""users.google_sub, users.google_email

Revision ID: 10eec4108bf9
Revises: 3d5e6c8d258d
Create Date: 2026-09-03

HAND-WRITTEN, per README §74.

A third proof of identity on `users`, laid out exactly like
`39abd1e38b90_facebook_login.py` — two nullable, unique columns, null in every
existing row, nothing backfilled, nothing enforced.

⚠️ THIS MIGRATION ENFORCES NOTHING. `settings.staff_google_only` starts False
and stays False until an operator flips it after `python -m app.promote
--audit` shows every staff row bound — the same discipline
`a71c4e8d5b93_mfa.py`'s docstring states for MFA, for the identical reason:
correct operation must not depend on every staff member having signed in with
Google exactly once by the moment this lands. Applying it changes nothing
anybody can sign in with.

`google_sub` is Google's `sub` claim — stable for NOKVO's OAuth client
forever, and the lookup key on every sign-in after the first. `google_email`
is what PROVISIONS a row once (`python -m app.promote --google-email`); it is
never the login key afterwards, so a Workspace address reassigned to somebody
new cannot inherit the previous holder's session — see
`app/identity/google.py` and `app/api/auth.py:_google_account_for`.

Both UNIQUE and null-tolerant, the same reasoning §71's facebook_user_id
index already establishes: SQLite and Postgres both treat NULLs in a unique
index as distinct, so every not-yet-provisioned account coexists happily.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "10eec4108bf9"
down_revision: Union[str, Sequence[str], None] = "3d5e6c8d258d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("google_sub", sa.String(length=255), nullable=True)
    )
    op.add_column(
        "users", sa.Column("google_email", sa.String(length=320), nullable=True)
    )
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
    op.create_index(
        "ix_users_google_email", "users", ["google_email"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_users_google_email", table_name="users")
    op.drop_index("ix_users_google_sub", table_name="users")
    op.drop_column("users", "google_email")
    op.drop_column("users", "google_sub")
