"""Whether a menu's prices already contain the GST.

Revision ID: b5e9d47c31a8
Revises: f7d3a812c56e
Create Date: 2026-09-17

HAND-WRITTEN, per README §56.

    restaurants.prices_include_gst   where the tax comes from
    orders.tax_included              what was true when THIS order was placed

⚠️ **BOTH DEFAULT FALSE, WHICH IS EXACTLY WHAT EVERY EXISTING ROW ALREADY
DOES.** Today every restaurant has `tax_rate` added on top of the menu price. A
default of True would silently reduce the price of every order on the platform
and understate the tax on every invoice issued afterwards.

⚠️ **AND THE ORDER COLUMN IS A SNAPSHOT, NOT A DERIVATION.** The tax invoice's
taxable value is `subtotal − tax` for an inclusive menu and `subtotal` for an
exclusive one. Reading the restaurant's CURRENT flag at invoice time would
restate an already-issued document every time somebody flipped a switch — the
failure `invoices.tax_rate_percent` and `orders.delivery_address_text` are both
frozen copies to prevent.

Nothing is backfilled, and nothing needs to be: `false` is the historically
accurate answer for every row that exists.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b5e9d47c31a8"
down_revision = "f7d3a812c56e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(
            sa.Column(
                "prices_include_gst",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
    with op.batch_alter_table("orders") as batch:
        batch.add_column(
            sa.Column(
                "tax_included",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("tax_included")
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("prices_include_gst")
