"""Durable, encrypted WhatsApp inbound work."""
import sqlalchemy as sa
from alembic import op

revision = "d98b51c703a2"
down_revision = "c3d81f6a4e29"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("whatsapp_accounts", sa.Column("menu_flow_id", sa.String(64)))
    op.create_table("inbound_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_message_id", sa.String(200), nullable=False, unique=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("partition", sa.String(64), nullable=False),
        sa.Column("payload_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_inbound_partition", "inbound_messages", ["partition", "id"])
    op.create_index("ix_inbound_status", "inbound_messages", ["status", "available_at"])


def downgrade():
    op.drop_table("inbound_messages")
    op.drop_column("whatsapp_accounts", "menu_flow_id")
