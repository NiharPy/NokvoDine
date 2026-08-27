"""facebook login

A second proof of identity on `users`, and room for accounts that have only
one of them.

TWO CHANGES, AND THE SECOND IS THE RISKY ONE.

`facebook_user_id` is the app-scoped id Meta reports for a person, for NOKVO's
app alone. UNIQUE, because it is the lookup key on every Facebook sign-in and
two rows carrying one id would mean whichever was found first got the session.
Nullable, and null in every existing row: nobody is linked by migration, and
nobody's role or restaurant changes here.

`password_hash` BECOMES NULLABLE, because an account created by signing in with
Facebook has no password at all. The alternative — writing an unusable
placeholder — is what most codebases do and is worse: a placeholder is a value,
values get compared, and `app/core/security.py` verifies against a dummy hash of
a string that is checked into this repository. Null cannot be mistaken for a
password. That function was changed in the same commit to refuse a null hash
outright rather than let the dummy stand in for one; this migration is not safe
without it.

Nothing is backfilled and nothing is dropped, so downgrade is clean as long as
no Facebook-only account exists yet — see the note there.

Revision ID: 39abd1e38b90
Revises: f6b788904242
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '39abd1e38b90'
down_revision: Union[str, Sequence[str], None] = 'f6b788904242'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # `batch_alter_table` so this also applies to the SQLite file local
    # development uses — SQLite cannot ALTER a column in place, and making
    # `password_hash` nullable is exactly such an alter.
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("facebook_user_id", sa.String(length=64), nullable=True))
        batch.alter_column(
            "password_hash", existing_type=sa.String(length=255), nullable=True
        )

    # UNIQUE, and null-tolerant: both SQLite and Postgres treat NULLs in a
    # unique index as distinct, so every unlinked account coexists happily.
    op.create_index(
        "ix_users_facebook_user_id", "users", ["facebook_user_id"], unique=True
    )


def downgrade() -> None:
    """Downgrade schema."""
    # NOT SAFE ONCE SOMEBODY HAS SIGNED IN WITH FACEBOOK AND NOTHING ELSE.
    # Those rows have a null `password_hash`, and restoring NOT NULL will
    # refuse — correctly. Reversing this means deciding what happens to those
    # accounts first, which is a data question rather than a schema one, so it
    # is left to fail loudly instead of being papered over with a placeholder
    # hash that would be a working password.
    op.drop_index("ix_users_facebook_user_id", table_name="users")
    with op.batch_alter_table("users") as batch:
        batch.alter_column(
            "password_hash", existing_type=sa.String(length=255), nullable=False
        )
        batch.drop_column("facebook_user_id")
