"""whatsapp message usage, by Meta's four billing categories

Revision ID: a2f95c6d31b7
Revises: f3a8b6c9d201
Create Date: 2026-09-08

One row per OUTBOUND message, written from the status webhook. See
`app/models/message_usage.py` for why the category comes from Meta rather than
from the send path, and `app/messaging/usage.py` for the write.

`native_enum=False` on the category, matching every other enum in this schema:
the values are stored as a plain VARCHAR, so adding a category later is a code
change rather than a Postgres `ALTER TYPE` — which cannot run inside a
transaction and therefore cannot run inside a migration.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a2f95c6d31b7"
down_revision: Union[str, Sequence[str], None] = "f3a8b6c9d201"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_message_usage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider_message_id", sa.String(length=200), nullable=False),
        # SET NULL, not CASCADE: a deleted restaurant does not un-send its
        # messages, and the invoice still has them.
        sa.Column("restaurant_id", sa.Integer(), nullable=True),
        sa.Column("phone_number_id", sa.String(length=64), nullable=True),
        sa.Column("recipient_wa_id", sa.String(length=32), nullable=True),
        sa.Column(
            "category",
            sa.Enum(
                "service",
                "marketing",
                "utility",
                "authentication",
                "unknown",
                name="message_category",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("billable", sa.Boolean(), nullable=False),
        sa.Column("pricing_model", sa.String(length=16), nullable=True),
        sa.Column("pricing_type", sa.String(length=40), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        # The deduplication mechanism, not an index for speed: three statuses
        # arrive per message and only the first may become a row.
        sa.UniqueConstraint(
            "provider_message_id", name="uq_message_usage_provider_msg_id"
        ),
    )
    op.create_index(
        "ix_message_usage_occurred", "whatsapp_message_usage", ["occurred_at"]
    )
    op.create_index(
        "ix_message_usage_restaurant_occurred",
        "whatsapp_message_usage",
        ["restaurant_id", "occurred_at"],
    )
    op.create_index(
        "ix_message_usage_category_occurred",
        "whatsapp_message_usage",
        ["category", "occurred_at"],
    )
    op.create_index(
        op.f("ix_whatsapp_message_usage_restaurant_id"),
        "whatsapp_message_usage",
        ["restaurant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_whatsapp_message_usage_restaurant_id"),
        table_name="whatsapp_message_usage",
    )
    op.drop_index(
        "ix_message_usage_category_occurred", table_name="whatsapp_message_usage"
    )
    op.drop_index(
        "ix_message_usage_restaurant_occurred", table_name="whatsapp_message_usage"
    )
    op.drop_index("ix_message_usage_occurred", table_name="whatsapp_message_usage")
    op.drop_table("whatsapp_message_usage")
