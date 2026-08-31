"""The delivery wallet: balance, ledger, and top-up intents.

Three tables, and nothing else. No column is added to `restaurants`: whether a
restaurant is on the wallet model is answered by whether it HAS a wallet row,
which is what keeps this from switching off dispatch for every existing
restaurant on the day it ships. See `app/models/wallet.py`.

⚠️ WRITTEN BY HAND. `--autogenerate` is still unusable in this repository:
`e0c9fb22d8a2` records that it emits twenty-odd unrelated operations — JSON to
JSONB rewrites on four tables, VARCHAR to Enum alterations on five columns, and
`drop_index('ix_deliveries_order')` and `drop_index('ix_deliveries_status_col')`,
two indexes the courier dispatcher's candidate query depends on. That drift is
real and still unfixed; it is not this revision's business.

⚠️ `delivery_wallet_entries.payment_id` IS UNIQUE, AND THAT IS THE IDEMPOTENCY.
Razorpay retries a webhook until it gets a fast 2xx, so a redelivered
`payment.captured` is the normal case and crediting twice is real money. A
PLAIN unique constraint rather than a partial index: both Postgres and SQLite
treat NULLs as distinct in a unique index, so the debits — which carry no
payment id — do not collide with one another. There is nothing here for a
`WHERE payment_id IS NOT NULL` to buy.

The money columns are `BigInteger`, like every other money column in this
schema. Integer paise, never floats (README §5).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c4e8b0a71f39"
down_revision: Union[str, Sequence[str], None] = "b7f4a1c93de2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ENTRY_KINDS = ("topup", "debit", "refund", "adjustment")
_TOPUP_STATES = ("pending", "paid", "failed")


def upgrade() -> None:
    op.create_table(
        "delivery_wallets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("balance_paise", sa.BigInteger(), nullable=False),
        sa.Column(
            "low_balance_warned_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_delivery_wallets_restaurant_id",
        "delivery_wallets",
        ["restaurant_id"],
        unique=True,
    )

    op.create_table(
        "delivery_wallet_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("wallet_id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(*_ENTRY_KINDS, name="wallet_entry_kind", native_enum=False),
            nullable=False,
        ),
        # Signed: top-ups positive, debits negative, so the balance is one SUM.
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("balance_after_paise", sa.BigInteger(), nullable=False),
        # SET NULL: deleting a delivery must never delete the record that money
        # moved for it.
        sa.Column("delivery_id", sa.Integer(), nullable=True),
        sa.Column("payment_id", sa.String(length=64), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["wallet_id"], ["delivery_wallets.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["delivery_id"], ["deliveries.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id", name="uq_wallet_entry_payment"),
    )
    op.create_index(
        "ix_delivery_wallet_entries_wallet_id",
        "delivery_wallet_entries",
        ["wallet_id"],
    )
    op.create_index(
        "ix_delivery_wallet_entries_restaurant_id",
        "delivery_wallet_entries",
        ["restaurant_id"],
    )
    op.create_index(
        "ix_delivery_wallet_entries_kind", "delivery_wallet_entries", ["kind"]
    )
    op.create_index(
        "ix_delivery_wallet_entries_delivery_id",
        "delivery_wallet_entries",
        ["delivery_id"],
    )
    op.create_index(
        "ix_delivery_wallet_entries_created_at",
        "delivery_wallet_entries",
        ["created_at"],
    )

    op.create_table(
        "wallet_topups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("razorpay_order_id", sa.String(length=64), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(*_TOPUP_STATES, name="topup_status", native_enum=False),
            nullable=False,
        ),
        sa.Column("payment_id", sa.String(length=64), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("razorpay_order_id", name="uq_topup_order"),
    )
    op.create_index(
        "ix_wallet_topups_restaurant_id", "wallet_topups", ["restaurant_id"]
    )
    op.create_index(
        "ix_wallet_topups_razorpay_order_id", "wallet_topups", ["razorpay_order_id"]
    )
    op.create_index("ix_wallet_topups_status", "wallet_topups", ["status"])
    op.create_index("ix_wallet_topups_payment_id", "wallet_topups", ["payment_id"])
    op.create_index("ix_wallet_topups_created_at", "wallet_topups", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_wallet_topups_created_at", table_name="wallet_topups")
    op.drop_index("ix_wallet_topups_payment_id", table_name="wallet_topups")
    op.drop_index("ix_wallet_topups_status", table_name="wallet_topups")
    op.drop_index("ix_wallet_topups_razorpay_order_id", table_name="wallet_topups")
    op.drop_index("ix_wallet_topups_restaurant_id", table_name="wallet_topups")
    op.drop_table("wallet_topups")

    op.drop_index(
        "ix_delivery_wallet_entries_created_at",
        table_name="delivery_wallet_entries",
    )
    op.drop_index(
        "ix_delivery_wallet_entries_delivery_id",
        table_name="delivery_wallet_entries",
    )
    op.drop_index(
        "ix_delivery_wallet_entries_kind", table_name="delivery_wallet_entries"
    )
    op.drop_index(
        "ix_delivery_wallet_entries_restaurant_id",
        table_name="delivery_wallet_entries",
    )
    op.drop_index(
        "ix_delivery_wallet_entries_wallet_id",
        table_name="delivery_wallet_entries",
    )
    op.drop_table("delivery_wallet_entries")

    op.drop_index(
        "ix_delivery_wallets_restaurant_id", table_name="delivery_wallets"
    )
    op.drop_table("delivery_wallets")
