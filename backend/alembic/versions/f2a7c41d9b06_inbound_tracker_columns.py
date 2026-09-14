"""What the voice tracker counts after the payload is gone.

A finished inbound row keeps its identifiers and drops its content, which is
what makes erasure and deduplication co-exist. That leaves nothing to count: a
REFUSED voice note leaves `error` behind, but a successful one is
indistinguishable from a typed message the moment it completes.

These three columns are metadata rather than content — a provider message type,
a duration in seconds, a timestamp — so they can outlive `payload_encrypted`
without outliving the diner's privacy.

⚠️ ALL NULLABLE, AND EVERY ROW WRITTEN BEFORE THIS IS NULL. `kind IS NULL`
means "enqueued before the tracker existed", not "not a voice note", and the
endpoint filters on `kind = 'audio'` rather than on `kind != 'text'` for exactly
that reason.
"""

import sqlalchemy as sa
from alembic import op

revision = "f2a7c41d9b06"
down_revision = "c58d3f0a6b17"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inbound_messages", sa.Column("kind", sa.String(24), nullable=True))
    op.add_column(
        "inbound_messages", sa.Column("audio_seconds", sa.Float(), nullable=True)
    )
    op.add_column(
        "inbound_messages",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_inbound_kind", "inbound_messages", ["kind", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_inbound_kind", table_name="inbound_messages")
    op.drop_column("inbound_messages", "completed_at")
    op.drop_column("inbound_messages", "audio_seconds")
    op.drop_column("inbound_messages", "kind")
