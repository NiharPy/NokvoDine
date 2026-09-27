"""Takeaway: a fulfilment mode on carts and orders, and an offer per restaurant.

HAND-WRITTEN, per README §56.

Three columns, and all three are `NOT NULL` with a server default rather than
nullable. That is the whole compatibility story:

    orders.fulfilment_mode       -> 'delivery'
    carts.fulfilment_mode        -> 'delivery'
    restaurants.fulfilment_modes -> 'delivery_only'

⚠️ **NULLABLE WOULD HAVE BEEN THE EASY CHOICE AND THE WRONG ONE.** Every
consumer of these branches on a two- or three-valued enum; a null would add a
fourth state meaning "written before takeaway existed", and every branch in the
application would have to decide what that meant. Every order ever placed on
this platform WAS a delivery, so saying so is a record and not an assumption.

⚠️ **AND `restaurants` DEFAULTS TO `delivery_only`, NOT `both`.** The default is
what every restaurant already does. `both` would silently start asking every
diner on the platform "delivery or takeaway?" on behalf of kitchens that never
agreed to offer collection — a product change smuggled in as a migration
default. `app/models/restaurant.py:delivery_radius_km` makes the same argument
about NULL meaning "no check": nothing changes for anybody until somebody sets
a value.

⚠️ **NO DATA MIGRATION AND NO GUARDS, UNLIKE `c81f4a27e6d3`.** That one refused
to run against rows it could not safely reinterpret. This one reinterprets
nothing: the server default is applied to existing rows by the database, and it
is the only value those rows could ever have meant.

Revision ID: a94f1c7d3e28
Revises: d6a93f24c81b
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a94f1c7d3e28"
down_revision = "d6a93f24c81b"
branch_labels = None
depends_on = None


# ⚠️ `native_enum=False` MIRRORS THE MODELS, AND IS NOT A DETAIL. Every enum in
# this schema is stored as a VARCHAR — `payouts.status` is a plain String(16),
# `order_status` and `cart_status` are both `native_enum=False`. A real
# Postgres ENUM here would need CREATE TYPE, would need dropping on downgrade,
# and would make adding `dine_in` later a migration instead of a code change.
# DITA's second half is coming; leave the door open.
_MODE = sa.Enum(
    "delivery", "takeaway", name="fulfilment_mode", native_enum=False
)
_MODES = sa.Enum(
    "delivery_only",
    "takeaway_only",
    "both",
    name="fulfilment_modes",
    native_enum=False,
)


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column(
            "fulfilment_mode",
            _MODE,
            nullable=False,
            server_default="delivery",
        ),
    )
    # Indexed on orders alone. The kitchen board filters by it and the settler
    # does not; a cart is only ever read one row at a time, by its own id.
    op.create_index(
        "ix_orders_fulfilment_mode", "orders", ["fulfilment_mode"]
    )

    op.add_column(
        "carts",
        sa.Column(
            "fulfilment_mode",
            _MODE,
            nullable=False,
            server_default="delivery",
        ),
    )

    op.add_column(
        "restaurants",
        sa.Column(
            "fulfilment_modes",
            _MODES,
            nullable=False,
            server_default="delivery_only",
        ),
    )


def downgrade() -> None:
    op.drop_column("restaurants", "fulfilment_modes")
    op.drop_column("carts", "fulfilment_mode")
    op.drop_index("ix_orders_fulfilment_mode", table_name="orders")
    op.drop_column("orders", "fulfilment_mode")
