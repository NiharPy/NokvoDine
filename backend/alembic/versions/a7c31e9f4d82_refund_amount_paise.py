"""Record what a cancelled order's refund was for, in paise.

The refund used to be the whole total on every path, so there was nothing to
remember. Retaining the service fee on a diner's own cancellation makes the
figure a decision rather than a derivation, and it has to survive a retry:
`refund_id_for` is deterministic and Cashfree is idempotent on it, so a second
attempt that arrives at a different amount is ignored rather than corrected.

NULLABLE, AND DELIBERATELY NOT BACKFILLED. A null means "cancelled before this
column existed", and `refundable_paise` reads that as the full total — which is
the rule those orders were actually cancelled under. Backfilling a computed
figure onto them would invent a retention that never happened, and on any row
whose refund is still in flight it would change the amount mid-refund.
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c31e9f4d82"
down_revision = "f6a9d2c4b7e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch:
        batch.add_column(
            sa.Column("refund_amount_paise", sa.BigInteger(), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("refund_amount_paise")
