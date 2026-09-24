"""Remember which riders have been sent the app.

⚠️ A COLUMN RATHER THAN "SEND IT FROM THE CREATE ENDPOINT". A rider is added
from the console, and a WhatsApp send that fails there either loses the invite
or fails the request the owner was making — neither of which is acceptable for
a message whose whole job is onboarding. Nullable, so every rider who already
exists is invited on the next tick of the loop rather than silently missed; and
nulling it again is what "resend" means, which is why there is no second
column for attempts.

Revision ID: b4e17c9a2f30
Revises: a7c31e9f4d82
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b4e17c9a2f30"
down_revision = "a7c31e9f4d82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "delivery_partners",
        sa.Column("app_invited_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Partial in effect: only rows still awaiting an invite are scanned, which
    # is the query the loop runs on every tick and is empty in the steady state.
    op.create_index(
        "ix_delivery_partners_uninvited",
        "delivery_partners",
        ["app_invited_at"],
        postgresql_where=sa.text("app_invited_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_delivery_partners_uninvited", table_name="delivery_partners")
    op.drop_column("delivery_partners", "app_invited_at")
