"""Where each restaurant's marketing templates stand with Meta.

A cache of Meta's answer rather than the answer — see the model docstring. The
row exists so the console can say "still with Meta" instead of failing a send,
and so a campaign can be refused before anybody pays for it.
"""

import sqlalchemy as sa
from alembic import op

revision = "b8d2f30a5c19"
down_revision = "a3e5b81c7f42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "marketing_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("shape_key", sa.String(32), nullable=False),
        sa.Column("template_name", sa.String(64), nullable=False),
        sa.Column("language", sa.String(16), nullable=False, server_default="en"),
        sa.Column("status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("rejection_reason", sa.String(300), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "restaurant_id", "shape_key", name="uq_marketing_template_shape"
        ),
    )
    op.create_index(
        "ix_marketing_templates_restaurant_id",
        "marketing_templates",
        ["restaurant_id"],
    )
    op.create_index(
        "ix_marketing_templates_status",
        "marketing_templates",
        ["restaurant_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_marketing_templates_status", table_name="marketing_templates")
    op.drop_index(
        "ix_marketing_templates_restaurant_id", table_name="marketing_templates"
    )
    op.drop_table("marketing_templates")
