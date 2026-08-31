"""Customer support tickets, and who at the restaurant answers them.

One table and two columns.

⚠️ WRITTEN BY HAND, for `e0c9fb22d8a2`'s reason: `--autogenerate` still emits
twenty-odd unrelated operations here, including two `drop_index` calls the
courier dispatcher's candidate query depends on. That drift is real and is not
this revision's business.

⚠️ `support_email` IS ADDED BUT NOTHING SENDS TO IT YET. There is no mail
vendor on this deployment, so a ticket reaches a restaurant through the console
and nowhere else. The column exists now so the address is collected from the
day the feature ships rather than backfilled later — and so the gap is a
visible absence rather than an implied one.

The index on `(restaurant_id, status)` is what the ranking penalty reads on
every discovery search: "how many open tickets does this kitchen have". Without
it that becomes a scan on the busiest read path in the product.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d1f7c3a95e84"
down_revision: Union[str, Sequence[str], None] = "c4e8b0a71f39"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATES = ("open", "answered", "closed")


def upgrade() -> None:
    op.create_table(
        "support_tickets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("diner_wa_id", sa.String(length=32), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(*_STATES, name="ticket_status", native_enum=False),
            nullable=False,
        ),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("response", sa.Text(), nullable=True),
        sa.Column("responded_by", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_support_tickets_restaurant_id", "support_tickets", ["restaurant_id"]
    )
    op.create_index("ix_support_tickets_order_id", "support_tickets", ["order_id"])
    op.create_index(
        "ix_support_tickets_diner_wa_id", "support_tickets", ["diner_wa_id"]
    )
    op.create_index("ix_support_tickets_status", "support_tickets", ["status"])
    op.create_index(
        "ix_support_tickets_created_at", "support_tickets", ["created_at"]
    )
    # What the ranking penalty reads on every search.
    op.create_index(
        "ix_support_open_by_restaurant",
        "support_tickets",
        ["restaurant_id", "status", "created_at"],
    )

    op.add_column(
        "restaurants", sa.Column("support_name", sa.String(length=120), nullable=True)
    )
    op.add_column(
        "restaurants",
        sa.Column("support_email", sa.String(length=200), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("restaurants", "support_email")
    op.drop_column("restaurants", "support_name")

    op.drop_index("ix_support_open_by_restaurant", table_name="support_tickets")
    op.drop_index("ix_support_tickets_created_at", table_name="support_tickets")
    op.drop_index("ix_support_tickets_status", table_name="support_tickets")
    op.drop_index("ix_support_tickets_diner_wa_id", table_name="support_tickets")
    op.drop_index("ix_support_tickets_order_id", table_name="support_tickets")
    op.drop_index("ix_support_tickets_restaurant_id", table_name="support_tickets")
    op.drop_table("support_tickets")
