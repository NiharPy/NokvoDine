"""Use PayU for newly created subscription mandates.

Existing Cashfree subscriptions are deliberately preserved: a mandate cannot
be transferred between providers. They must be re-authorized before changing
their row gateway.
"""

import sqlalchemy as sa
from alembic import op

revision = "f6a9d2c4b7e1"
down_revision = "d4b1c72ae905"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "subscriptions",
        "gateway",
        server_default="payu",
        existing_type=sa.String(16),
        existing_nullable=False,
    )
    with op.batch_alter_table("subscription_charges") as batch:
        batch.add_column(sa.Column("predebit_status", sa.String(64), nullable=True))
        batch.add_column(sa.Column("predebit_sent_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("request_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("invoice_display_number", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("subscription_charges") as batch:
        batch.drop_column("invoice_display_number")
        batch.drop_column("request_id")
        batch.drop_column("predebit_sent_at")
        batch.drop_column("predebit_status")
    op.alter_column(
        "subscriptions",
        "gateway",
        server_default="cashfree",
        existing_type=sa.String(16),
        existing_nullable=False,
    )
