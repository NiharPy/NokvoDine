"""Remember which orders the owner has already been chased about.

⚠️ EXACTLY-ONCE, BECAUSE THE ALTERNATIVE IS A LOOP THAT MESSAGES SOMEBODY EVERY
THIRTY SECONDS. The sweeper that finds unaccepted orders runs forever; without a
stamp, an order left at `new` overnight would cost a conversation per tick and
teach an owner to mute NOKVO.

Nullable, so every order that already exists is treated as un-alerted — which is
correct: none of them have been.

Revision ID: c5f28d1b7a94
Revises: b4e17c9a2f30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c5f28d1b7a94"
down_revision = "b4e17c9a2f30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("owner_alerted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("orders", "owner_alerted_at")
