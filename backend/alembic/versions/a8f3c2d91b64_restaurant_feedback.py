"""restaurant feedback inbox

Revision ID: a8f3c2d91b64
Revises: d4a1c7e93b58
Create Date: 2026-09-16
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a8f3c2d91b64"
down_revision: Union[str, Sequence[str], None] = "d4a1c7e93b58"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_KINDS = ("feedback", "feature")
_STATUSES = ("new", "reviewing", "planned", "done", "closed")


def upgrade() -> None:
    op.create_table(
        "restaurant_feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(*_KINDS, name="feedback_kind", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                *_STATUSES, name="feedback_status", native_enum=False, length=20
            ),
            nullable=False,
        ),
        sa.Column("submitted_by", sa.String(length=120), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("page_path", sa.String(length=240), nullable=True),
        sa.Column("admin_notes", sa.Text(), nullable=True),
        sa.Column("triaged_by_user_id", sa.Integer(), nullable=True),
        sa.Column("triaged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["triaged_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_restaurant_feedback_restaurant_id",
        "restaurant_feedback",
        ["restaurant_id"],
    )
    op.create_index(
        "ix_restaurant_feedback_user_id",
        "restaurant_feedback",
        ["user_id"],
    )
    op.create_index("ix_restaurant_feedback_kind", "restaurant_feedback", ["kind"])
    op.create_index("ix_restaurant_feedback_status", "restaurant_feedback", ["status"])
    op.create_index(
        "ix_restaurant_feedback_triaged_by_user_id",
        "restaurant_feedback",
        ["triaged_by_user_id"],
    )
    op.create_index(
        "ix_restaurant_feedback_created_at",
        "restaurant_feedback",
        ["created_at"],
    )
    op.create_index(
        "ix_restaurant_feedback_status_created",
        "restaurant_feedback",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_restaurant_feedback_restaurant_created",
        "restaurant_feedback",
        ["restaurant_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_restaurant_feedback_restaurant_created", table_name="restaurant_feedback"
    )
    op.drop_index(
        "ix_restaurant_feedback_status_created", table_name="restaurant_feedback"
    )
    op.drop_index("ix_restaurant_feedback_created_at", table_name="restaurant_feedback")
    op.drop_index(
        "ix_restaurant_feedback_triaged_by_user_id", table_name="restaurant_feedback"
    )
    op.drop_index("ix_restaurant_feedback_status", table_name="restaurant_feedback")
    op.drop_index("ix_restaurant_feedback_kind", table_name="restaurant_feedback")
    op.drop_index("ix_restaurant_feedback_user_id", table_name="restaurant_feedback")
    op.drop_index(
        "ix_restaurant_feedback_restaurant_id", table_name="restaurant_feedback"
    )
    op.drop_table("restaurant_feedback")
