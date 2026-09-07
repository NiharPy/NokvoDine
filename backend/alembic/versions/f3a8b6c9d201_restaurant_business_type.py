"""restaurant business type for conditional KYC

Revision ID: f3a8b6c9d201
Revises: e7b2f4a91c60
Create Date: 2026-09-07
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a8b6c9d201"
down_revision: Union[str, Sequence[str], None] = "e7b2f4a91c60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(
            sa.Column(
                "business_type",
                sa.String(length=32),
                nullable=False,
                server_default="company",
            )
        )

    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column("business_type", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("business_type")
