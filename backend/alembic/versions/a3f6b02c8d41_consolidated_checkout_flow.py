"""the consolidated checkout flow, beside v2 and the static one

Revision ID: a3f6b02c8d41
Revises: f2c7a91d4e63
Create Date: 2026-09-10

A third id rather than repointing the second. v2 is PUBLISHED and Meta cannot
update a published flow, so the two must coexist — which also means the ladder
degrades one rung at a time instead of failing whole. See README §110.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3f6b02c8d41"
down_revision: Union[str, Sequence[str], None] = "f2c7a91d4e63"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.add_column(sa.Column("cart_flow_v3_id", sa.String(length=64)))


def downgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.drop_column("cart_flow_v3_id")
