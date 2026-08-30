"""The restaurant's own rider: partners, runs, pings, feedback.

Four tables, and two columns on existing ones.

⚠️ WRITTEN BY HAND. `--autogenerate` is not usable in this repository right
now: `e0c9fb22d8a2` records that it produces twenty-odd unrelated operations —
JSON to JSONB rewrites on four tables, VARCHAR to Enum alterations on five
columns, and `drop_index('ix_deliveries_order')` and
`drop_index('ix_deliveries_status_col')`, two indexes the courier dispatcher's
candidate query depends on. That drift between the models and the live database
is still there and still deserves its own reviewed revision. It is not this one.

⚠️ `orders.status` IS NOT TOUCHED, THOUGH `OrderStatus` GAINED `ready` IN THIS
SAME CHANGE. `Enum(native_enum=False)` sizes its VARCHAR from the longest
member and creates no CHECK constraint — verified against the live database and
recorded in `d5b83f1c9a47`, which added `preparing` and `out_for_delivery` for
the same reason. `out_for_delivery` is 16 characters and is still the longest;
`ready` is 5. There is no column to widen and no constraint to alter, and
`tests/orders/test_lifecycle_states.py` fails loudly if that stops being true.

THE PARTIAL UNIQUE INDEX IS THE ONE THING WORTH READING TWICE. Two people
carrying the same food is not a state a retry may produce, so `delivery_runs`
carries `uq_live_run_per_order` over `('offered','started')` — the same idiom
as `uq_live_delivery_per_order` and `uq_active_cart_per_diner`. Re-offering an
order after a rider gives up is a legitimate second row; a concurrent double
offer is not.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b7f4a1c93de2"
down_revision: Union[str, Sequence[str], None] = "e0c9fb22d8a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RUN_STATES = ("offered", "started", "delivered", "cancelled")

#: The predicate the partial index is built on. One literal, used by `upgrade`
#: and mirrored in `app/models/self_delivery.py:LIVE_RUN` — if they disagree,
#: the database permits a second live rider that the model believes impossible.
_LIVE = "status IN ('offered','started')"


def upgrade() -> None:
    op.create_table(
        "delivery_partners",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("restaurant_id", "phone", name="uq_partner_phone"),
    )
    op.create_index(
        "ix_delivery_partners_restaurant_id", "delivery_partners", ["restaurant_id"]
    )
    op.create_index("ix_delivery_partners_phone", "delivery_partners", ["phone"])

    op.create_table(
        "delivery_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("partner_id", sa.Integer(), nullable=True),
        sa.Column("partner_phone", sa.String(length=20), nullable=True),
        # Nullable: the run is written in `set_status`'s transaction and the
        # link is minted later, by whoever hands it over. See the model.
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.Enum(*_RUN_STATES, name="run_status", native_enum=False),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("offered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message_id", sa.String(length=128), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_msg_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        # SET NULL: removing a rider must never delete the record of the
        # deliveries they made.
        sa.ForeignKeyConstraint(
            ["partner_id"], ["delivery_partners.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_delivery_runs_order_id", "delivery_runs", ["order_id"])
    op.create_index(
        "ix_delivery_runs_restaurant_id", "delivery_runs", ["restaurant_id"]
    )
    op.create_index("ix_delivery_runs_partner_id", "delivery_runs", ["partner_id"])
    op.create_index(
        "ix_delivery_runs_token_hash", "delivery_runs", ["token_hash"], unique=True
    )
    op.create_index("ix_delivery_runs_status", "delivery_runs", ["status"])
    op.create_index("ix_delivery_runs_expires_at", "delivery_runs", ["expires_at"])
    op.create_index("ix_delivery_runs_message_id", "delivery_runs", ["message_id"])
    op.create_index("ix_delivery_runs_created_at", "delivery_runs", ["created_at"])

    # ONE LIVE RIDER PER ORDER. See the module docstring.
    op.create_index(
        "uq_live_run_per_order",
        "delivery_runs",
        ["order_id"],
        unique=True,
        sqlite_where=sa.text(_LIVE),
        postgresql_where=sa.text(_LIVE),
    )

    op.create_table(
        "delivery_pings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("accuracy_m", sa.Float(), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["delivery_runs.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_delivery_pings_run_id", "delivery_pings", ["run_id"])
    op.create_index(
        "ix_delivery_pings_recorded_at", "delivery_pings", ["recorded_at"]
    )

    op.create_table(
        "order_feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_order_feedback_order_id", "order_feedback", ["order_id"], unique=True
    )
    op.create_index(
        "ix_order_feedback_restaurant_id", "order_feedback", ["restaurant_id"]
    )
    op.create_index(
        "ix_order_feedback_created_at", "order_feedback", ["created_at"]
    )

    # The diner's tracking link, hashed. Nullable because every order that
    # already exists has none, and inventing one would be worse than admitting
    # it — the same reasoning `c7e21a4f9d30` gives for the address columns.
    op.add_column(
        "orders",
        sa.Column("tracking_token_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_orders_tracking_token_hash",
        "orders",
        ["tracking_token_hash"],
        unique=True,
    )

    # The third flow, beside `cart_flow_id` and `customize_flow_id`.
    op.add_column(
        "whatsapp_accounts",
        sa.Column("tracking_flow_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_accounts", "tracking_flow_id")

    op.drop_index("ix_orders_tracking_token_hash", table_name="orders")
    op.drop_column("orders", "tracking_token_hash")

    op.drop_index("ix_order_feedback_created_at", table_name="order_feedback")
    op.drop_index("ix_order_feedback_restaurant_id", table_name="order_feedback")
    op.drop_index("ix_order_feedback_order_id", table_name="order_feedback")
    op.drop_table("order_feedback")

    op.drop_index("ix_delivery_pings_recorded_at", table_name="delivery_pings")
    op.drop_index("ix_delivery_pings_run_id", table_name="delivery_pings")
    op.drop_table("delivery_pings")

    op.drop_index("uq_live_run_per_order", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_created_at", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_message_id", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_expires_at", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_status", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_token_hash", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_partner_id", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_restaurant_id", table_name="delivery_runs")
    op.drop_index("ix_delivery_runs_order_id", table_name="delivery_runs")
    op.drop_table("delivery_runs")

    op.drop_index("ix_delivery_partners_phone", table_name="delivery_partners")
    op.drop_index(
        "ix_delivery_partners_restaurant_id", table_name="delivery_partners"
    )
    op.drop_table("delivery_partners")
