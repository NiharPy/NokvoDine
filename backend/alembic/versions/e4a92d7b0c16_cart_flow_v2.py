"""the endpoint-backed checkout flow, beside the static one

Revision ID: e4a92d7b0c16
Revises: b71e4c2a9f38
Create Date: 2026-09-09

A second id rather than repointing `cart_flow_id`. The static flow is published
and needs no endpoint, so it renders even when this application is down —
keeping it is what stops checkout inheriting our uptime. See README §103.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e4a92d7b0c16"
down_revision: Union[str, Sequence[str], None] = "b71e4c2a9f38"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.add_column(sa.Column("cart_flow_v2_id", sa.String(length=64)))


def downgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.drop_column("cart_flow_v2_id")
