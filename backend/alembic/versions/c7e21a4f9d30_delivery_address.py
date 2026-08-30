"""delivery addresses, remembered per restaurant and snapshotted onto the order

WHAT THIS CLOSES. Until now no NOKVO order carried a delivery address. `orders`
held four money columns, the diner's WhatsApp id and its lines — nothing about
where any of it was going. The kitchen found out by telephone, or did not. The
schema had already noticed: `RejectionReason.cannot_deliver` renders as "they
can't deliver to that address", a rejection reason for something nothing asked
for.

TWO PLACES, ON PURPOSE.

`diner_addresses` is the address book a diner picks from — tenant-scoped, soft
deleted, sorted by `last_used_at`. It is scoped rather than hung off `diners`
because `diners` is deliberately the only table here with no `restaurant_id`,
and a home address is not the kind of thing that table exists to hold. See
`app/models/address.py`.

The `orders.delivery_*` columns are a SNAPSHOT of the address as it stood when
the order was placed, exactly as `order_items.name` and `price_paise` snapshot
the dish. A diner editing "Home" next month must not silently rewrite where last
month's order went, and a diner deleting it must not blank the record entirely.
`diner_address_id` is kept for provenance and is `ON DELETE SET NULL`.

EVERYTHING IS NULLABLE, and that is not laziness. Existing orders have no
address and inventing one would be worse than the null. Coordinates are null
until something geocodes an address, which nothing does yet — the typed address
is stored verbatim, because a PIN code guessed by a regex reads exactly like one
that was looked up.

Revision ID: c7e21a4f9d30
Revises: b3d17c904e55
Create Date: 2026-08-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c7e21a4f9d30'
down_revision: Union[str, Sequence[str], None] = 'b3d17c904e55'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "diner_addresses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("diner_wa_id", sa.String(length=32), nullable=False),
        # The only column guaranteed to be populated: what the diner typed.
        sa.Column("raw", sa.String(length=300), nullable=False),
        sa.Column("label", sa.String(length=40), nullable=True),
        sa.Column("google_place_id", sa.String(length=128), nullable=True),
        sa.Column("formatted_address", sa.String(length=300), nullable=True),
        sa.Column("house_number", sa.String(length=40), nullable=True),
        sa.Column("floor", sa.String(length=40), nullable=True),
        sa.Column("landmark", sa.String(length=120), nullable=True),
        sa.Column("area", sa.String(length=120), nullable=True),
        sa.Column("city", sa.String(length=80), nullable=True),
        sa.Column("pincode", sa.String(length=12), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=True),
        sa.Column("longitude", sa.Float(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_diner_addresses_restaurant_id",
        "diner_addresses",
        ["restaurant_id"],
    )
    # The one query this table serves: "this diner's addresses at this
    # restaurant, most recently used first."
    op.create_index(
        "ix_diner_addresses_lookup",
        "diner_addresses",
        ["restaurant_id", "diner_wa_id", "last_used_at"],
    )

    op.add_column(
        "orders", sa.Column("delivery_address_text", sa.String(length=300), nullable=True)
    )
    op.add_column("orders", sa.Column("delivery_address", sa.JSON(), nullable=True))
    op.add_column("orders", sa.Column("delivery_lat", sa.Float(), nullable=True))
    op.add_column("orders", sa.Column("delivery_lng", sa.Float(), nullable=True))
    op.add_column("orders", sa.Column("diner_address_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_orders_diner_address_id",
        "orders",
        "diner_addresses",
        ["diner_address_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Downgrade schema.

    Drops the columns before the table, because the foreign key points that way.
    A downgrade loses every stored address, which is correct — there is nowhere
    else for them to live once the table is gone, and leaving orphaned text on
    `orders` would be worse than losing it cleanly.
    """
    op.drop_constraint("fk_orders_diner_address_id", "orders", type_="foreignkey")
    for column in (
        "diner_address_id",
        "delivery_lng",
        "delivery_lat",
        "delivery_address",
        "delivery_address_text",
    ):
        op.drop_column("orders", column)

    op.drop_index("ix_diner_addresses_lookup", table_name="diner_addresses")
    op.drop_index("ix_diner_addresses_restaurant_id", table_name="diner_addresses")
    op.drop_table("diner_addresses")
