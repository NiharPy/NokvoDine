"""diner_sessions.pending_quote — a courier's price, across one exchange

Revision ID: b8d51f2ac407
Revises: a3e17f4c82b9
Create Date: 2026-08-30

A COLUMN RATHER THAN A TABLE, and the reasoning is `pending_flow`'s two lines
up: the lifetime is one exchange, so a table would be one that needs sweeping.
JSON rather than a string because what has to survive the round trip is
structured — the fee, the fee the diner was already shown, and the address the
quote was for, which may be a transient row-less one the diner asked us not to
save and which would otherwise be lost between the question and the answer.

NULLABLE, no backfill. Every session mid-flight across this deploy has no
pending quote, which is exactly what null means.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "b8d51f2ac407"
down_revision = "a3e17f4c82b9"
branch_labels = None
depends_on = None

# The same JSON type `pending_flow` uses: JSONB on Postgres, plain JSON on
# SQLite so the offline suite can create the table at all.
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "diner_sessions", sa.Column("pending_quote", _JSON, nullable=True)
    )


def downgrade() -> None:
    op.drop_column("diner_sessions", "pending_quote")
