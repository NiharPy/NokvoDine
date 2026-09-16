"""Payout batches: money leaving NOKVO for a restaurant's bank account.

Revision ID: e2c6b95a0d14
Revises: a8f3c2d91b64
Create Date: 2026-09-16

HAND-WRITTEN, per README §56.

⚠️ **THE FIRST TABLES IN THIS SCHEMA THAT SEND MONEY TO A THIRD PARTY.**
`orders` collects, `orders.refund_*` gives back to the person who paid, and the
delivery wallet spends against a courier. This pays a restaurant out of NOKVO's
own balance, because Easy Split is not enabled on the merchant account (§132,
and the ledger `7b7e473` built on top of it).

WHAT IS ADDED, AND WHY EACH IS NOT DERIVABLE FROM SOMETHING THAT EXISTS

    payouts.amount_paise      FROZEN at queue time. `settlements.owed_*` can
                              always recompute what is owed NOW; a transfer has
                              to keep meaning what it meant when it was sent, or
                              the money that left and the money we think left
                              stop matching.
    payouts.transfer_id       our id at the gateway. UNIQUE, and that constraint
                              IS the idempotency — the same role
                              `orders.payment_txnid` plays for money coming in.
    payout_items.live         whether this row still claims its order.

⚠️ **`live` EXISTS BECAUSE POSTGRES FORBIDS A SUBQUERY IN AN INDEX PREDICATE.**
The natural way to write "one live batch per order" is a partial unique index
over `payouts.status`, and `CREATE UNIQUE INDEX … WHERE payout_id IN (SELECT …)`
is rejected outright. It would have read correctly, passed review, passed SQLite
in some form, and failed HERE. The flag is what the predicate can evaluate
without leaving the row.

⚠️ AND NULL REPEATS FREELY UNDER A UNIQUE CONSTRAINT IN SQL, which is what
`restaurants.cashfree_beneficiary_id` needs: every restaurant that has not been
registered with Payouts yet carries NULL and they all coexist.

⚠️ **`cashfree_vendor_id` IS NOT REUSED, AND THE TEMPTATION TO IS THE TRAP.**
That column is an EASY SPLIT vendor — a different Cashfree product with a
different API and a different object. A beneficiary is who a PAYOUT is sent to.
Sharing one column would mean an id minted by one product being sent to the
other, which fails in the least useful possible place: at the transfer.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e2c6b95a0d14"
down_revision = "a8f3c2d91b64"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payouts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("transfer_id", sa.String(length=64), nullable=False),
        sa.Column("beneficiary_id", sa.String(length=64)),
        sa.Column("gateway_reference", sa.String(length=120)),
        sa.Column("last_error", sa.String(length=500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
    )
    op.create_unique_constraint("uq_payout_transfer_id", "payouts", ["transfer_id"])
    op.create_index("ix_payouts_status", "payouts", ["status", "id"])
    op.create_index("ix_payouts_restaurant", "payouts", ["restaurant_id", "id"])
    op.create_index("ix_payouts_restaurant_id", "payouts", ["restaurant_id"])

    op.create_table(
        "payout_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "payout_id",
            sa.Integer(),
            sa.ForeignKey("payouts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "order_id",
            sa.Integer(),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("share_paise", sa.BigInteger(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_payout_items_payout_id", "payout_items", ["payout_id"])
    op.create_index("ix_payout_items_order_id", "payout_items", ["order_id"])

    # The rule that stops an order being paid for twice. See the module
    # docstring for why the predicate reads `live` rather than a status.
    op.create_index(
        "uq_live_payout_per_order",
        "payout_items",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("live"),
        sqlite_where=sa.text("live = 1"),
    )

    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(
            sa.Column("cashfree_beneficiary_id", sa.String(length=64))
        )


def downgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("cashfree_beneficiary_id")
    op.drop_index("uq_live_payout_per_order", table_name="payout_items")
    op.drop_table("payout_items")
    op.drop_table("payouts")
