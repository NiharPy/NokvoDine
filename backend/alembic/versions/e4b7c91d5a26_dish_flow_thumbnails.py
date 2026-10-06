"""What the dine-in Flow needs: dish thumbnails, and a flow id to send.

HAND-WRITTEN, per README §56.

Two nullable columns, one feature (§191):

    menu_items.image_thumb_b64          the photo, small enough for a picker
    whatsapp_accounts.table_flow_id     the form itself, once provisioned

⚠️ **BASE64 IN A COLUMN, WHICH LOOKS LIKE A MISTAKE AND IS NOT.** `image_url`
one line above holds a URL because the WhatsApp Cloud API fetches media BY URL.
A Flow list component does the opposite: its `image` property carries the bytes
INLINE, capped at 100KB of encoded payload, and Meta never fetches anything. The
two columns describe the same photograph for two surfaces that disagree about
how to receive it, so they cannot be collapsed however alike they look.

⚠️ **AND IT IS STORED RATHER THAN DERIVED BECAUSE OF A TEN-SECOND TIMEOUT.** A
Flows endpoint request times out after ten seconds and the dine-in menu shows a
dozen dishes at once. Fetching a dozen photographs from blob storage and
re-encoding each one inside that budget is not something to rely on — and it
would happen again on every screen exchange, not once per upload.

⚠️ **NOT BACKFILLED HERE, AND THAT IS DELIBERATE.** The bytes live in object
storage, not in Postgres: filling this column means fetching every existing dish
photo over the network and re-encoding it, which is not something a migration
should do — a migration that makes HTTP calls is one that fails halfway through
on a flaky link and leaves a schema half-applied. `app/menu/thumbnails.py`
backfills it as a separate, re-runnable step, and NULL is a correct intermediate
state throughout: a menu row with no picture still sells food.

Revision ID: e4b7c91d5a26
Revises: d8a2c61f4b37
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e4b7c91d5a26"
down_revision = "d8a2c61f4b37"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "menu_items", sa.Column("image_thumb_b64", sa.Text(), nullable=True)
    )
    # Null is "not provisioned", exactly as its three siblings are — the ladder
    # degrades one rung at a time rather than failing whole.
    op.add_column(
        "whatsapp_accounts", sa.Column("table_flow_id", sa.String(64), nullable=True)
    )


def downgrade() -> None:
    # ⚠️ DROPPING `table_flow_id` ORPHANS THE FLOW OBJECTS AT META, which the
    # reconciler then recreates under the same name on its next run — the
    # arrangement `ensure_order_flow` is idempotent by name for. The thumbnails
    # are recoverable too: every one is derived from `image_url`, which stays,
    # and `app/menu/thumbnails.py` rebuilds the lot.
    op.drop_column("whatsapp_accounts", "table_flow_id")
    op.drop_column("menu_items", "image_thumb_b64")
