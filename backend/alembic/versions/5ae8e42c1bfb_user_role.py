"""user role

The first authorisation axis in the system. Until now `users` carried only
identity and tenancy — `restaurant_id` answers "which restaurant", never "may
you" — so every authenticated account was equal and there was nowhere to say
that one of them is NOKVO staff.

Backfills every existing row to `owner`. Nobody becomes a superadmin by
migration; the first one is minted deliberately with
`python -m app.promote <username> --superadmin`.

Revision ID: 5ae8e42c1bfb
Revises: f2af74162668
Create Date: 2026-08-26 21:53:45.280778

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5ae8e42c1bfb'
down_revision: Union[str, Sequence[str], None] = 'f2af74162668'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # `batch_alter_table` so this also applies to the SQLite file the offline
    # suite and local development use — SQLite cannot ALTER a column in place.
    #
    # Added WITH a server default so existing rows are backfilled by the
    # database in one statement rather than by a Python loop, then the default
    # is dropped: the application owns the value from here, and a server-side
    # default would silently paper over a model that forgot to set it.
    with op.batch_alter_table("users") as batch:
        batch.add_column(
            sa.Column(
                "role",
                sa.String(length=20),
                nullable=False,
                server_default="owner",
            )
        )
    op.create_index("ix_users_role", "users", ["role"])

    with op.batch_alter_table("users") as batch:
        batch.alter_column("role", server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_users_role", table_name="users")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("role")
