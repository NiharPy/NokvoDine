"""Sittings, the shared cart, and dine-in's third fulfilment mode.

HAND-WRITTEN, per README §56.

Two new tables, five new columns and three constraint rewrites. §189 created
`restaurant_tables` and nothing else; this is the half that touches a live
ordering path, which is why it is a separate revision.

    table_sittings              one group's visit to one table
    table_sitting_members       one phone at that sitting
    restaurants.dine_in_enabled the capability, defaulting off
    carts.table_sitting_id      what makes one cart shared
    cart_items.added_by_wa_id   who put the line in it
    orders.table_sitting_id     which visit a round belongs to
    order_items.ordered_by_*    the attribution, snapshotted

⚠️ **`cart_items.added_by_wa_id` IS NOT NULL, AND NULL WOULD HAVE BEEN A SILENT
REGRESSION ON EVERY DELIVERY ORDER.** It joins `uq_cart_line`, and Postgres
treats NULLs as DISTINCT in a unique index — so a nullable column would stop
that constraint deduplicating personal carts at all. `CartService.add_item`
leans on the IntegrityError to find the line it should increment, so a diner
adding a second biryani would get two rows of "biryani ×1" instead of one row of
×2, with nothing raised anywhere. `cart_items.variant_key` made the same choice
for the same reason, which is why the sentinel is `''`.

⚠️ **AND THE `server_default` IS NOT THE HISTORICAL ANSWER HERE, UNLIKE EVERY
OTHER MIGRATION IN THIS DIRECTORY THAT USES ONE.** In `b2e87a4f16d9` and
`a94f1c7d3e28` the default IS what the existing rows always meant. Here `''`
means "the cart's own diner", and the true value for an existing line is
recoverable exactly — every cart written before this revision has exactly one
diner — so the backfill below sets it from `carts.diner_wa_id`. The default
exists only to keep the PREVIOUS application binary's blind inserts succeeding
for the length of a deploy, when it is still writing `cart_items` rows without
this column. A reader who assumes `''` means "nobody" is reading it wrong.

⚠️ **`uq_active_cart_per_diner` IS DROPPED AND REBUILT, NOT ALTERED.** Postgres
has no ALTER INDEX for a partial predicate. It gains
`AND table_sitting_id IS NULL` so it applies to personal carts only: a dine-in
cart carries the `''` sentinel in `diner_wa_id`, and without the added predicate
every dine-in cart in one restaurant would collide on `(restaurant_id, '')` —
the second table to seat anybody would simply fail to open a cart.

⚠️ **`carts.diner_wa_id` STAYS NOT NULL.** The obvious alternative was to make
it nullable, and it was rejected: `app/diagnose.py` already does
`cart.diner_wa_id[-4:]`, which is `''` on a sentinel and a `TypeError` on a
null — inside a diagnostic script nobody runs until something else is already
broken. Keeping the column NOT NULL also means no downstream reader becomes
three-valued.

⚠️ **NO `fulfilment_mode` CHANGE APPEARS HERE, AND THAT IS THE POINT.**
`a94f1c7d3e28` chose `native_enum=False` so that "adding `dine_in` later" would
be a code change rather than a migration: SQLAlchemy 2.0 defaults
`create_constraint=False`, so the column is a plain VARCHAR with no CHECK to
amend. The value fits because the column was sized from `"delivery"` at 8
characters and `"dine_in"` is 7.

⚠️ **`table_sitting_members` CARRIES `restaurant_id` DENORMALISED**, for
`menu_items.restaurant_id`'s stated reason — "so tenant scoping never has to
join through categories". The seating lookup runs on every inbound message.

Revision ID: d8a2c61f4b37
Revises: c3f1a7e49d82
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d8a2c61f4b37"
down_revision = "c3f1a7e49d82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------- the sitting
    op.create_table(
        "table_sittings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "table_id",
            sa.Integer(),
            sa.ForeignKey("restaurant_tables.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "closed_by_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_table_sittings_restaurant_id", "table_sittings", ["restaurant_id"]
    )
    op.create_index("ix_table_sittings_table_id", "table_sittings", ["table_id"])
    op.create_index(
        "ix_table_sittings_restaurant_closed",
        "table_sittings",
        ["restaurant_id", "closed_at"],
    )
    # The race guard: two diners scanning one sticker at once get one sitting.
    # Application-level "find or open" cannot be made safe against that.
    op.create_index(
        "uq_open_sitting_per_table",
        "table_sittings",
        ["table_id"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
        sqlite_where=sa.text("closed_at IS NULL"),
    )

    op.create_table(
        "table_sitting_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "sitting_id",
            sa.Integer(),
            sa.ForeignKey("table_sittings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("diner_wa_id", sa.String(32), nullable=False),
        # The WhatsApp profile name, captured at seating. Nullable: a diner can
        # have none, and nothing else in this schema stores one — `diners` has
        # no name column, so this is not a denormalisation of anything.
        sa.Column("display_name", sa.String(120), nullable=True),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_table_sitting_members_sitting_id", "table_sitting_members", ["sitting_id"]
    )
    op.create_index(
        "ix_table_sitting_members_restaurant_id",
        "table_sitting_members",
        ["restaurant_id"],
    )
    op.create_index(
        "ix_sitting_members_restaurant_diner",
        "table_sitting_members",
        ["restaurant_id", "diner_wa_id"],
    )
    op.create_unique_constraint(
        "uq_sitting_member", "table_sitting_members", ["sitting_id", "diner_wa_id"]
    )

    # ---------------------------------------------------------- the capability
    op.add_column(
        "restaurants",
        sa.Column(
            "dine_in_enabled",
            sa.Boolean(),
            nullable=False,
            # False is the current behaviour for every existing row: a scan at a
            # restaurant that has not turned this on falls through to the
            # ordinary greeting. A default of true would open a feature nobody
            # has tables for.
            server_default=sa.text("false"),
        ),
    )

    # --------------------------------------------------------- the shared cart
    op.add_column(
        "carts",
        sa.Column(
            "table_sitting_id",
            sa.Integer(),
            sa.ForeignKey("table_sittings.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_carts_table_sitting_id", "carts", ["table_sitting_id"])

    op.add_column(
        "cart_items",
        sa.Column(
            "added_by_wa_id",
            sa.String(32),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    # ⚠️ THE TRUE VALUE, RECOVERED RATHER THAN DEFAULTED. Every cart written
    # before this revision has exactly one diner, so each of its lines was added
    # by that diner. Leaving them at `''` would be recording "the cart's own
    # diner" where the actual id is known — and the id is what a kitchen ticket
    # for an older order would print.
    op.execute(
        """
        UPDATE cart_items
        SET added_by_wa_id = carts.diner_wa_id
        FROM carts
        WHERE cart_items.cart_id = carts.id
          AND cart_items.added_by_wa_id = ''
        """
    )

    # ⚠️ **CHECKED BEFORE REBUILDING, SO A FAILURE NAMES ITS CAUSE.** The old
    # constraint forbade duplicates on the first three columns, so widening it
    # cannot create any — but if the backfill above has somehow produced two
    # identical lines, `create_unique_constraint` fails with an index error that
    # says nothing about which cart. Fail loudly instead.
    duplicates = op.get_bind().execute(
        sa.text(
            """
            SELECT cart_id, menu_item_id, variant_key, added_by_wa_id, COUNT(*)
            FROM cart_items
            GROUP BY cart_id, menu_item_id, variant_key, added_by_wa_id
            HAVING COUNT(*) > 1
            """
        )
    ).fetchall()
    if duplicates:
        raise RuntimeError(
            "cart_items has duplicate lines under the widened uq_cart_line; "
            f"refusing to rebuild it: {duplicates[:5]}"
        )

    op.drop_constraint("uq_cart_line", "cart_items", type_="unique")
    op.create_unique_constraint(
        "uq_cart_line",
        "cart_items",
        ["cart_id", "menu_item_id", "variant_key", "added_by_wa_id"],
    )

    # Postgres has no ALTER INDEX for a partial predicate, so this is a drop and
    # a rebuild. No existing row has `table_sitting_id` set, so the narrowed
    # predicate changes nothing about what is currently enforced.
    op.drop_index("uq_active_cart_per_diner", table_name="carts")
    op.create_index(
        "uq_active_cart_per_diner",
        "carts",
        ["restaurant_id", "diner_wa_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active' AND table_sitting_id IS NULL"),
        sqlite_where=sa.text("status = 'active' AND table_sitting_id IS NULL"),
    )
    op.create_index(
        "uq_active_cart_per_sitting",
        "carts",
        ["table_sitting_id"],
        unique=True,
        postgresql_where=sa.text(
            "status = 'active' AND table_sitting_id IS NOT NULL"
        ),
        sqlite_where=sa.text("status = 'active' AND table_sitting_id IS NOT NULL"),
    )

    # ------------------------------------------------------------- the order
    op.add_column(
        "orders",
        sa.Column(
            "table_sitting_id",
            sa.Integer(),
            sa.ForeignKey("table_sittings.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_orders_table_sitting_id", "orders", ["table_sitting_id"])

    # Nullable and not backfilled: every existing line belongs to an order with
    # one diner, named on the order itself. Inventing a per-line answer for them
    # would be writing a fact nobody recorded.
    op.add_column(
        "order_items", sa.Column("ordered_by_name", sa.String(120), nullable=True)
    )
    op.add_column(
        "order_items", sa.Column("ordered_by_wa_id", sa.String(32), nullable=True)
    )


def downgrade() -> None:
    # ⚠️ THIS LOSES WHO ORDERED WHAT AT EVERY TABLE, and it is not recoverable:
    # `orders.diner_wa_id` names only whoever paid for a round, so a six-person
    # ticket collapses to one name. Every open sitting becomes unreachable too —
    # the carts hanging off it go with the FK, so a table mid-meal loses the
    # round it was building.
    op.drop_column("order_items", "ordered_by_wa_id")
    op.drop_column("order_items", "ordered_by_name")
    op.drop_index("ix_orders_table_sitting_id", table_name="orders")
    op.drop_column("orders", "table_sitting_id")

    op.drop_index("uq_active_cart_per_sitting", table_name="carts")
    op.drop_index("uq_active_cart_per_diner", table_name="carts")
    op.create_index(
        "uq_active_cart_per_diner",
        "carts",
        ["restaurant_id", "diner_wa_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )

    op.drop_constraint("uq_cart_line", "cart_items", type_="unique")
    op.create_unique_constraint(
        "uq_cart_line", "cart_items", ["cart_id", "menu_item_id", "variant_key"]
    )
    op.drop_column("cart_items", "added_by_wa_id")

    op.drop_index("ix_carts_table_sitting_id", table_name="carts")
    op.drop_column("carts", "table_sitting_id")
    op.drop_column("restaurants", "dine_in_enabled")

    op.drop_table("table_sitting_members")
    op.drop_index("uq_open_sitting_per_table", table_name="table_sittings")
    op.drop_table("table_sittings")
