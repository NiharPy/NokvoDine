"""One boolean: whether the cart's fulfilment mode is an ANSWER or a default.

HAND-WRITTEN, per README §56.

`a94f1c7d3e28` gave carts `fulfilment_mode NOT NULL DEFAULT 'delivery'`, and
argued that case at length: a nullable enum would have meant "written before
takeaway existed" and forced a fourth state into every branch. That argument
still holds, and this column is its consequence. With no null available,
`delivery` on a cart means either "the diner chose delivery" or "nobody has been
asked", and the greeting now asks — so the cart screen needs to know which, or
it asks the one diner who has already answered a second time.

⚠️ **FALSE FOR EVERY EXISTING ROW, WHICH IS THE TRUTH ABOUT THEM.** No diner was
ever asked before their cart was full, so no open cart on the platform carries an
answer. They keep the two buttons on the cart summary exactly as they have since
§169 — nothing changes for a cart mid-flight when this deploys.

⚠️ **AND `NOT NULL` WITH A SERVER DEFAULT, NOT NULLABLE**, for the same reason
the three columns before it were: `sa.false()` rather than `"0"` so Postgres gets
`false` and SQLite gets its integer, which is what `app/models/cart.py` declares.

Revision ID: b3d7f1a52c94
Revises: a94f1c7d3e28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b3d7f1a52c94"
down_revision = "a94f1c7d3e28"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "carts",
        sa.Column(
            "fulfilment_chosen",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("carts", "fulfilment_chosen")
