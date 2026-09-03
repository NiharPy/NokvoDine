"""whatsapp_accounts.bot_enabled, diner_sessions.bot_paused_until, bot_sent_messages

Revision ID: 1de941d15892
Revises: b83e15c7a204
Create Date: 2026-09-03

HAND-WRITTEN, per README §56.

Two switches for the same problem — a diner talking to a bot while the owner
is also typing in the same WhatsApp thread — at two different scopes.

⚠️ `bot_enabled` DEFAULTS TRUE, NOT FALSE. Every account that exists today has
a working bot; a migration that defaulted the switch off would turn every live
restaurant's ordering bot off on deploy. `server_default=sa.true()` as well as
the Python default, so a row written by anything that is not the ORM —
`app/seed.py`, a migration, a psql session — lands answering, not silent.

`bot_paused_until` is nullable and stays null for every existing row, which is
exactly "not paused" — the strict, safe reading. Nothing here can start a
pause; only `app/messaging/gate.py` does that, later, on a live echo.

`bot_sent_messages` is new and starts empty. See its model docstring in
`app/models/messaging.py` for why it exists: telling apart an echo of the
owner's own typing from an echo of a message WE sent.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "1de941d15892"
down_revision: Union[str, Sequence[str], None] = "b83e15c7a204"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_accounts",
        sa.Column(
            "bot_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "diner_sessions",
        sa.Column("bot_paused_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "bot_sent_messages",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("provider_message_id", sa.String(200), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "provider_message_id", name="uq_bot_sent_provider_msg_id"
        ),
    )
    op.create_index(
        "ix_bot_sent_messages_sent_at", "bot_sent_messages", ["sent_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_bot_sent_messages_sent_at", table_name="bot_sent_messages")
    op.drop_table("bot_sent_messages")
    op.drop_column("diner_sessions", "bot_paused_until")
    op.drop_column("whatsapp_accounts", "bot_enabled")
