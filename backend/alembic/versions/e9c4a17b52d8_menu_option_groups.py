"""per-item customization groups, their prices, and the spice migration

WHAT THIS REPLACES. `menu_items.customizable` is a JSON `list[str]`, and in the
whole history of this codebase the only member anyone has put in it is the
literal `"spice"` — tested by five expressions of the form
`"spice" in (item.customizable or [])`. There was no option list, no price, no
required flag and no cardinality, so a burrito with a choice of sauce and a
priced extra filling could not be described at all.

⚠️ THE PRICE COLUMN IS THE POINT. `menu_options.price_delta_paise` is the first
thing in this schema that can change what a cart line costs. It lives in a
column so the server can look it up: a diner's client sends option **ids**, and
`app/cart/options.py:price_options` turns ids into money. Nothing over the wire
carries an amount, which is what keeps README §5's "pricing is deterministic
code" true now that add-ons exist.

THREE TABLES CHANGE BESIDES THE TWO NEW ONES.

`cart_items` gains `options_paise` and `options`, and its `variant_key` widens
from 200 to 659 — a number DERIVED from the caps in
`app/models/cart.py:MAX_VARIANT_KEY` rather than chosen. A dish may carry six
groups of ten options, a multi-select group's value is a `+`-joined list of ids,
and overflowing a `String` does not raise: it truncates, and two different
orders would silently fold into one cart line. 400 was the first guess and the
tests refused it.

`order_items` gains the same two columns, which is what stops
`app/orders/service.py` narrowing the cart's whole customization dict down to a
single `spice` string. Every other choice a diner made — and paid for — was
being dropped between the cart and the kitchen ticket.

THE SPICE MIGRATION IS DATA, NOT SCHEMA, and runs last. Every item with
`customizable` containing `"spice"` gets a real group. `menu_items.spice` is
untouched: that column is the dish's own heat, which discovery filters on, and
it merely shares a word with the question asked of a diner. `customizable`
keeps its value too, as a legacy mirror — the stdlib demo agent at the repo root
reads it and README §5/§6 freeze that file.

Revision ID: e9c4a17b52d8
Revises: d4f83b1c6e27
Create Date: 2026-08-29

"""
from datetime import UTC, datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9c4a17b52d8'
down_revision: Union[str, Sequence[str], None] = 'd4f83b1c6e27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "menu_option_groups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("menu_item_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=80), nullable=False),
        # `min_select >= 1` IS what "required" means. No separate flag: two
        # fields that must agree are a bug factory.
        sa.Column("min_select", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_select", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "min_select >= 0 AND max_select >= 1 AND min_select <= max_select",
            name="ck_option_group_bounds",
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["menu_item_id"], ["menu_items.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_menu_option_groups_restaurant_id", "menu_option_groups", ["restaurant_id"]
    )
    op.create_index(
        "ix_menu_option_groups_menu_item_id", "menu_option_groups", ["menu_item_id"]
    )
    op.create_index(
        "ix_menu_option_groups_item", "menu_option_groups",
        ["menu_item_id", "sort_order"],
    )

    op.create_table(
        "menu_options",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        # SIGNED. "Small, −₹30" is a real menu line, and modelling discounts
        # separately would mean two ways to change a price.
        sa.Column(
            "price_delta_paise", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"], ["menu_option_groups.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_menu_options_restaurant_id", "menu_options", ["restaurant_id"])
    op.create_index("ix_menu_options_group_id", "menu_options", ["group_id"])
    op.create_index("ix_menu_options_group", "menu_options", ["group_id", "sort_order"])

    op.add_column(
        "cart_items",
        sa.Column("options_paise", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column("cart_items", sa.Column("options", sa.JSON(), nullable=True))
    op.alter_column(
        "cart_items",
        "variant_key",
        existing_type=sa.String(length=200),
        type_=sa.String(length=659),
        existing_nullable=False,
    )

    op.add_column(
        "order_items",
        sa.Column("options_paise", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column("order_items", sa.Column("options", sa.JSON(), nullable=True))

    _migrate_spice()


def _migrate_spice() -> None:
    """Turn every `customizable: ["spice"]` dish into a real option group.

    IN PYTHON, READING THE MODULE THE APPLICATION READS. The level list and the
    group title come from `app/cart/spice.py`, which is also what
    `OrderService._spice_of` matches on to keep `OrderItem.spice` populated.
    Spelling them again in SQL is how the two drift apart — the same reasoning
    `b3d17c904e55` used for phone numbers.

    IDEMPOTENT. A dish that already has a group with this title is skipped, so
    re-running against a partially migrated database does not double it.
    """
    from app.cart.spice import SPICE_DEFAULT, SPICE_GROUP_TITLE, SPICE_LEVELS

    bind = op.get_bind()
    # A real datetime, not `sa.func.now()`. A SQL function object cannot be
    # a bind parameter — asyncpg refuses it as "expected a datetime" — and
    # the value only has to be a plausible creation time.
    now = datetime.now(UTC)

    rows = bind.execute(
        sa.text(
            "SELECT id, restaurant_id, customizable FROM menu_items"
            " WHERE customizable IS NOT NULL"
        )
    ).fetchall()

    made = 0
    for item_id, restaurant_id, customizable in rows:
        # JSON round-trips as a list on Postgres and may arrive as a string on
        # SQLite depending on the driver. Both are handled rather than assumed.
        if isinstance(customizable, str):
            import json

            try:
                customizable = json.loads(customizable)
            except ValueError:
                continue
        if not isinstance(customizable, list) or "spice" not in customizable:
            continue

        existing = bind.execute(
            sa.text(
                "SELECT id FROM menu_option_groups"
                " WHERE menu_item_id = :i AND lower(title) = lower(:t)"
            ),
            {"i": item_id, "t": SPICE_GROUP_TITLE},
        ).first()
        if existing is not None:
            continue

        group_id = bind.execute(
            sa.text(
                "INSERT INTO menu_option_groups"
                " (restaurant_id, menu_item_id, title, min_select, max_select,"
                "  sort_order, created_at)"
                " VALUES (:r, :i, :t, 1, 1, 0, :now) RETURNING id"
            ),
            {"r": restaurant_id, "i": item_id, "t": SPICE_GROUP_TITLE, "now": now},
        ).scalar()

        for order, level in enumerate(SPICE_LEVELS):
            bind.execute(
                sa.text(
                    "INSERT INTO menu_options"
                    " (restaurant_id, group_id, name, price_delta_paise,"
                    "  available, is_default, sort_order)"
                    " VALUES (:r, :g, :n, 0, true, :d, :s)"
                ),
                {
                    "r": restaurant_id,
                    "g": group_id,
                    "n": level,
                    "d": level == SPICE_DEFAULT,
                    "s": order,
                },
            )
        made += 1

    print(f"  spice groups created: {made}")


def downgrade() -> None:
    """Downgrade schema.

    The groups go with the tables, which takes the migrated spice groups with
    them — correct, because `menu_items.customizable` was never cleared and is
    still `["spice"]`, so the old picker resumes exactly where it left off.
    That mirror is the whole reason it was left in place.
    """
    op.drop_column("order_items", "options")
    op.drop_column("order_items", "options_paise")

    op.alter_column(
        "cart_items",
        "variant_key",
        existing_type=sa.String(length=659),
        type_=sa.String(length=200),
        existing_nullable=False,
    )
    op.drop_column("cart_items", "options")
    op.drop_column("cart_items", "options_paise")

    op.drop_index("ix_menu_options_group", table_name="menu_options")
    op.drop_index("ix_menu_options_group_id", table_name="menu_options")
    op.drop_index("ix_menu_options_restaurant_id", table_name="menu_options")
    op.drop_table("menu_options")

    op.drop_index("ix_menu_option_groups_item", table_name="menu_option_groups")
    op.drop_index("ix_menu_option_groups_menu_item_id", table_name="menu_option_groups")
    op.drop_index("ix_menu_option_groups_restaurant_id", table_name="menu_option_groups")
    op.drop_table("menu_option_groups")
