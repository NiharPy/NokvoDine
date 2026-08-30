"""the flow that asks a dish's customization questions

A SECOND FLOW ID, not a second screen on the first. The order flow is PUBLISHED,
and `app/onboarding/meta.py:ensure_order_flow` refuses to update a published
flow because Meta's own words are that one "cannot be deleted or updated
afterwards". Adding a CUSTOMIZE screen would have meant minting a replacement
order flow and repointing `cart_flow_id` — for a screen reached when a dish is
ADDED rather than when a cart is checked out, with its own lifecycle and a far
higher change rate.

Nullable, and null means the reply-button picker. `CustomizeFlow.offer` checks
it exactly as `CartFlow.offer` checks `cart_flow_id`, and returning None there
is a reason to use buttons rather than an error.

Revision ID: f2b6d09e3a41
Revises: e9c4a17b52d8
Create Date: 2026-08-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f2b6d09e3a41'
down_revision: Union[str, Sequence[str], None] = 'e9c4a17b52d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "whatsapp_accounts",
        sa.Column("customize_flow_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema.

    The column goes and every dish falls back to the reply-button picker, which
    is the path that stays for carts too big for a flow and WABAs with no flow
    provisioned. Nothing is lost but a nicer form.
    """
    op.drop_column("whatsapp_accounts", "customize_flow_id")
