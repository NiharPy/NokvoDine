"""couriers, dispatch attempts, and the counters that rank them

Nothing in this system moved food. `OrderStatus.out_for_delivery` meant "a human
pressed a button", and grepping the backend for courier, rider, dispatch or
driver found only an LLM model-picker. These three tables are the router's
memory.

⚠️ `delivery_status` IS NOT `order_status`. `app/models/order.py:COUNTED`
derives revenue, analytics and popularity FROM the order enum, on the reasoning
that "a literal tuple cannot notice a new state; a derivation cannot miss one".
A courier state added there would silently rewrite the books, so a delivery
carries its own lifecycle in its own column.

THE PARTIAL UNIQUE INDEX IS THE INTERESTING ONE. `deliveries` is one row per
ATTEMPT — a second courier after a failure is a legitimate second row — but two
couriers carrying the same food at once is not something a retry should be able
to produce. Same idiom as `uq_active_cart_per_diner`: unique on `order_id`, but
only over the live statuses, so history accumulates beneath it.

Revision ID: a3e17f4c82b9
Revises: f2b6d09e3a41
Create Date: 2026-08-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a3e17f4c82b9'
down_revision: Union[str, Sequence[str], None] = 'f2b6d09e3a41'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LIVE = "('pending','quoted','booked','assigned','picked_up')"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "courier_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        # Off by default: an account that exists is not one a restaurant has
        # agreed to use.
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        # Fernet JSON: client credentials, the provider's customer_id, and the
        # cached OAuth token. One opaque column, like
        # `whatsapp_accounts.credentials_encrypted` — adding a provider costs no
        # migration, and there is exactly one place a credential could be
        # selected into a log line.
        sa.Column("credentials_encrypted", sa.Text(), nullable=True),
        sa.Column("coverage", sa.JSON(), nullable=True),
        # The circuit breaker lives in the DATABASE, not in process memory:
        # several replicas, and an in-process breaker is one each worker has to
        # learn separately.
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("circuit_open_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "restaurant_id", "provider", name="uq_courier_account_per_provider"
        ),
    )
    op.create_index(
        "ix_courier_accounts_restaurant_id", "courier_accounts", ["restaurant_id"]
    )

    op.create_table(
        "deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=True),
        # Two fees, and the gap between them is the point: quoted is what the
        # diner was shown, booked is what the courier charged minutes later.
        sa.Column("quoted_fee_paise", sa.BigInteger(), nullable=True),
        sa.Column("booked_fee_paise", sa.BigInteger(), nullable=True),
        sa.Column("tracking_url", sa.String(length=500), nullable=True),
        sa.Column("courier_name", sa.String(length=120), nullable=True),
        sa.Column("courier_phone", sa.String(length=32), nullable=True),
        sa.Column("pickup_eta", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dropoff_eta", sa.DateTime(timezone=True), nullable=True),
        # Why this courier, including the ones that lost. Answering that a week
        # later is impossible if only the winner was recorded.
        sa.Column("decision", sa.JSON(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("booked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_deliveries_order_id", "deliveries", ["order_id"])
    op.create_index("ix_deliveries_restaurant_id", "deliveries", ["restaurant_id"])
    op.create_index("ix_deliveries_created_at", "deliveries", ["created_at"])
    # The dispatcher's candidate query: live rows, oldest first.
    op.create_index("ix_deliveries_status", "deliveries", ["status", "created_at"])
    # ONE LIVE COURIER PER ORDER, history beneath it.
    op.create_index(
        "uq_live_delivery_per_order",
        "deliveries",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text(f"status IN {_LIVE}"),
        sqlite_where=sa.text(f"status IN {_LIVE}"),
    )

    op.create_table(
        "courier_stats",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        # `booked` is the denominator of reliability, not `quoted`: a courier
        # that declined never made a promise, and counting a refusal as a
        # failure punishes the honest fast "no".
        sa.Column("booked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("delivered", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cancelled", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        # Sum and count, so a mean can be recomputed at any window without
        # storing every row.
        sa.Column(
            "pickup_eta_minutes_total",
            sa.Float(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "pickup_eta_samples", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "restaurant_id", "provider", name="uq_courier_stat_per_provider"
        ),
    )
    op.create_index(
        "ix_courier_stats_restaurant_id", "courier_stats", ["restaurant_id"]
    )


def downgrade() -> None:
    """Downgrade schema.

    Every delivery record goes with the tables. Correct: an order's own columns
    are untouched, so history of what was ORDERED survives — only the record of
    who carried it is lost, and there is nowhere else for that to live.
    """
    op.drop_index("ix_courier_stats_restaurant_id", table_name="courier_stats")
    op.drop_table("courier_stats")

    for name in (
        "uq_live_delivery_per_order",
        "ix_deliveries_status",
        "ix_deliveries_created_at",
        "ix_deliveries_restaurant_id",
        "ix_deliveries_order_id",
    ):
        op.drop_index(name, table_name="deliveries")
    op.drop_table("deliveries")

    op.drop_index("ix_courier_accounts_restaurant_id", table_name="courier_accounts")
    op.drop_table("courier_accounts")
