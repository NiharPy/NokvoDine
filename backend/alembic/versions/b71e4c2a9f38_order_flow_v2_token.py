"""a resolvable token for the checkout v2 Flow callback

Revision ID: b71e4c2a9f38
Revises: d98b51c703a2
Create Date: 2026-09-09

A decrypted Flow data-exchange request carries `flow_token` and nothing else
identifying. The order tracker resolves its token against an order; checkout v2
has no such natural key, so the token it mints is recorded on the diner's
session and looked up. A column rather than a key in `pending_flow` because the
lookup is BY TOKEN across diners, and no portable `WHERE` reaches inside JSON.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b71e4c2a9f38"
down_revision: Union[str, Sequence[str], None] = "d98b51c703a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("diner_sessions") as batch:
        batch.add_column(sa.Column("flow_v2_token", sa.String(length=64)))
    op.create_index(
        "ix_diner_sessions_flow_v2_token", "diner_sessions", ["flow_v2_token"]
    )


def downgrade() -> None:
    op.drop_index("ix_diner_sessions_flow_v2_token", table_name="diner_sessions")
    with op.batch_alter_table("diner_sessions") as batch:
        batch.drop_column("flow_v2_token")
