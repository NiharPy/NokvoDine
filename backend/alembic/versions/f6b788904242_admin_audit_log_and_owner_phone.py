"""admin audit log and owner phone

Two things the staff console needs before a rep can use it in a restaurant.

`admin_audit_log` is the trail for cross-tenant staff actions. `WhatsAppAccount
Event` already covers connection transitions and stays the source of truth for
those; this covers everything else a superadmin can do, which until now left no
trace at all.

`restaurants.owner_phone` is the OWNER's personal number, distinct from
`whatsapp_phone` (the shop's line, which discovery turns into a wa.me handoff).
Captured during onboarding ahead of the login flow that will use it, because
the rep visits the restaurant once.

Revision ID: f6b788904242
Revises: 5ae8e42c1bfb
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


# revision identifiers, used by Alembic.
revision: str = 'f6b788904242'
down_revision: Union[str, Sequence[str], None] = '5ae8e42c1bfb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "admin_audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        # SET NULL, not CASCADE: deleting an account must never delete the
        # record of what it did. `actor_name` below is what keeps the row
        # meaningful once the id is gone.
        sa.Column(
            "actor_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_name", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        # JSONB on Postgres, plain JSON elsewhere — the same variant
        # `app/core/db.py:JSONColumn` renders, so the DDL matches the model.
        sa.Column(
            "detail",
            sa.JSON().with_variant(JSONB(), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False
        ),
    )
    op.create_index(
        "ix_admin_audit_log_actor_user_id", "admin_audit_log", ["actor_user_id"]
    )
    op.create_index(
        "ix_admin_audit_target", "admin_audit_log", ["target_type", "target_id", "id"]
    )

    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(sa.Column("owner_phone", sa.String(length=20), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("owner_phone")

    op.drop_index("ix_admin_audit_target", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_actor_user_id", table_name="admin_audit_log")
    op.drop_table("admin_audit_log")
