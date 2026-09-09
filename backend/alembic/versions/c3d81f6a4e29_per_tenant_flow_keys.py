"""per-tenant flow endpoint token and key upload marker

Revision ID: c3d81f6a4e29
Revises: a2f95c6d31b7
Create Date: 2026-09-09

Both columns exist so a Flow data-exchange request can be attributed to a
tenant. Meta sends `{encrypted_flow_data, encrypted_aes_key, initial_vector}`
and nothing else, so the endpoint URL is the only place tenant identity can
live — and the private key that opens the request is chosen from it.

`flow_key_uploaded_at` is a marker rather than a convenience: the private key
lives inside `credentials_encrypted` where no WHERE clause can reach it, so
without this column `OnboardingReconciler` cannot select the accounts that need
a key. Nullable with no backfill on purpose — every existing row genuinely has
neither, which is the bug being fixed.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d81f6a4e29"
down_revision: Union[str, Sequence[str], None] = "a2f95c6d31b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.add_column(sa.Column("flow_endpoint_token", sa.String(length=64)))
        batch.add_column(
            sa.Column("flow_key_uploaded_at", sa.DateTime(timezone=True))
        )
        # Two accounts sharing a token would make tenant resolution a coin
        # flip, which is the cross-tenant leak the routing layer exists to
        # prevent — in a second place.
        batch.create_unique_constraint(
            "uq_whatsapp_flow_endpoint_token", ["flow_endpoint_token"]
        )


def downgrade() -> None:
    with op.batch_alter_table("whatsapp_accounts") as batch:
        batch.drop_constraint("uq_whatsapp_flow_endpoint_token", type_="unique")
        batch.drop_column("flow_key_uploaded_at")
        batch.drop_column("flow_endpoint_token")
