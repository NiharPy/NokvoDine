"""The tables a diner can sit at, and the codes printed on them.

HAND-WRITTEN, per README §56.

One table, `restaurant_tables`, which is the whole of README §189's schema:

    id, restaurant_id, code, label, active, created_at

⚠️ **THE CODE IS STORED IN PLAINTEXT, AND THAT IS THE DECISION, NOT AN
OVERSIGHT.** Every other opaque string this schema holds is a hashed bearer
credential — `terms_acceptances.token_hash`, `orders.tracking_token_hash` — and
`app/self_delivery/tokens.py` states the rule they follow: a token that reaches
a phone ends up in backups and screenshots, so only a hash is kept. A table code
is PRINTED ON FURNITURE. Hashing something already published on a sticker buys
nothing and costs the ability to show an owner what their own code is. See
`app/dine_in/codes.py` for the full argument and for what a code can actually
reach: one table's sitting, at one restaurant.

⚠️ **TWO UNIQUE CONSTRAINTS, AND THE LABEL ONE IS A PRODUCT DECISION.** The code
must be unique per restaurant because that is what a scan resolves against. The
LABEL must be unique per restaurant because a kitchen with two tables called "7"
has a ticket nobody can deliver — a waiter reading "Table 7" off the board has to
find exactly one table. Refusing the duplicate here is cheaper than a plate
going to the wrong room, and `app/api/tables.py` turns the IntegrityError into a
409 naming the label.

⚠️ **UNIQUENESS IS PER RESTAURANT, NEVER GLOBAL.** The tenant is resolved from
the Meta `phone_number_id` a scan arrives on (`app/channels/routing.py`), never
from the code — so two restaurants holding the same code is harmless, and a
global constraint would be one nothing enforces and nothing needs.

⚠️ **`active` DEFAULTS TRUE, WHICH IS THE ONLY SENSIBLE DEFAULT FOR A ROW THAT
DID NOT EXIST BEFORE.** Unlike `fee_borne_by_restaurant` or `prices_include_gst`,
there are no existing rows to preserve the behaviour of: this table is empty
until an owner adds something to it. A table is added because it is in use.

⚠️ **NOTHING ELSE MOVES IN THIS REVISION.** Sittings, the shared cart,
`cart_items.added_by_wa_id` and the rewritten `uq_cart_line` are §190's, and
they are the half that touches a live ordering path. This one creates an empty
table and is reversible without losing anything a diner can see — which is why
it ships on its own.

Revision ID: c3f1a7e49d82
Revises: b2e87a4f16d9
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c3f1a7e49d82"
down_revision = "b2e87a4f16d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "restaurant_tables",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # `TBL` + five characters — `app/dine_in/codes.py` owns the shape, and
        # `LENGTH` there is what sizes this column in the model.
        sa.Column("code", sa.String(8), nullable=False),
        sa.Column("label", sa.String(40), nullable=False),
        sa.Column(
            "active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        # NOT NULL with no server default, matching every other `created_at`
        # in this schema: the table is created empty and the model supplies the
        # value on insert, so there is no existing row to backfill.
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_restaurant_tables_restaurant_id", "restaurant_tables", ["restaurant_id"]
    )
    op.create_unique_constraint(
        "uq_table_restaurant_code", "restaurant_tables", ["restaurant_id", "code"]
    )
    op.create_unique_constraint(
        "uq_table_restaurant_label", "restaurant_tables", ["restaurant_id", "label"]
    )


def downgrade() -> None:
    # ⚠️ THIS LOSES EVERY PRINTED CODE, AND THE STICKERS DO NOT KNOW. A table
    # recreated afterwards mints a fresh code, so every QR already on a table
    # resolves to nothing and every scan falls through to the ordinary greeting.
    # Recoverable only by reprinting the whole floor — so a downgrade here is a
    # decision about furniture, not only about a schema.
    op.drop_index("ix_restaurant_tables_restaurant_id", table_name="restaurant_tables")
    op.drop_table("restaurant_tables")
