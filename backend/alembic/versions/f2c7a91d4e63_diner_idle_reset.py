"""when the diner last spoke, for abandoning a ghosted order

Revision ID: f2c7a91d4e63
Revises: e4a92d7b0c16
Create Date: 2026-09-10

Nullable with no backfill, deliberately. A default of `now()` would tell
`app/chat/idle.py` that every diner in the table spoke at deploy time; a
default of the epoch would abandon every open cart the moment this ships.
Null means "we have no record", and idle.py treats that as not idle — so the
first message after this migration starts the clock rather than ending an
order that may still be live.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f2c7a91d4e63"
down_revision: Union[str, Sequence[str], None] = "e4a92d7b0c16"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("diner_sessions") as batch:
        batch.add_column(
            sa.Column("last_diner_message_at", sa.DateTime(timezone=True))
        )


def downgrade() -> None:
    with op.batch_alter_table("diner_sessions") as batch:
        batch.drop_column("last_diner_message_at")
