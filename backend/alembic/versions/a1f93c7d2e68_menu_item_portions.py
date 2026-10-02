"""Portions: a per-dish counter that switches the dish off when it empties.

HAND-WRITTEN, per README §56.

Adds three columns to `menu_items` and one new table.

⚠️ **EVERY NEW COLUMN IS NULLABLE WITH NO SERVER DEFAULT, AND THAT IS THE
SAFETY PROPERTY OF THIS MIGRATION.** `portions_remaining IS NULL` means "this
kitchen does not count this dish", so every row that exists when this runs keeps
selling exactly as it did — no restaurant's behaviour changes until somebody
declares a prep in the console. A `server_default='0'` here would switch off
every dish on the platform at the moment of deploy, which is the same class of
mistake as a feature that retroactively closed every kitchen (README §79, where
`opens_at`/`closes_at` are nullable for the identical reason).

⚠️ **AND NULL IS NOT ZERO ANYWHERE IN THIS FEATURE.** 0 is "I prepped some and
they are gone" and switches the dish off; NULL is "I do not count this dish" and
is unlimited. Conflating them is the one way to break it, which is why the
check constraint below permits NULL explicitly rather than relying on a
three-valued-logic accident.

⚠️ **`inventory_movements.order_id` IS `SET NULL`, NOT `CASCADE`.** The ledger
has to outlive the orders it describes: an owner reconciling a day's prep
against a day's sales is doing it precisely because something looks wrong, and
deleting the evidence along with the order would leave the counter
unexplainable. `menu_item_id` DOES cascade — a movement is a fact about one
dish and means nothing once the dish is gone, because the answer to "which dish
was this?" was the row that was deleted.

⚠️ **THE CHECK CONSTRAINT IS LOAD-BEARING, NOT DECORATION.**
`app/menu/inventory.py` spends a portion with a single guarded statement —
`UPDATE … SET portions_remaining = portions_remaining - :qty WHERE id = :id AND
portions_remaining >= :qty` — and relies on `rowcount` to decide whether the
last portion was won. That statement cannot go negative. The constraint is what
would catch a future caller who decrements some other way, and it is why the
guarded UPDATE can be *relied* upon rather than merely expected to work.

Revision ID: a1f93c7d2e68
Revises: c7e2b95f8d41
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a1f93c7d2e68"
down_revision = "c7e2b95f8d41"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("menu_items", sa.Column("portions_remaining", sa.Integer(), nullable=True))
    op.add_column("menu_items", sa.Column("portions_initial", sa.Integer(), nullable=True))
    # Why the dish is off, which is a different question from whether. Non-null
    # means the counter switched it off; NULL with `available = false` means a
    # person did, by hand. Without this column the two are indistinguishable,
    # and a restored portion from a cancelled order would switch a dish back on
    # that an owner had deliberately pulled.
    op.add_column(
        "menu_items",
        sa.Column("sold_out_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_item_portions_non_negative",
        "menu_items",
        "portions_remaining IS NULL OR portions_remaining >= 0",
    )

    op.create_table(
        "inventory_movements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("menu_item_id", sa.Integer(), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        # NULL for an `untracked` movement, where there is no balance after.
        sa.Column("balance_after", sa.Integer(), nullable=True),
        # ⚠️ A PLAIN VARCHAR, NOT A POSTGRES ENUM TYPE. The model declares
        # `Enum(..., native_enum=False)`, which emits exactly this with no
        # CHECK — so a new `MovementReason` member needs no migration at all.
        # Same choice, for the same reason, as `courier_provider`.
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=True),
        sa.Column("actor", sa.String(length=320), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["menu_item_id"], ["menu_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="SET NULL"),
    )
    op.create_index(
        "ix_inventory_movements_restaurant_id", "inventory_movements", ["restaurant_id"]
    )
    # The console's ledger view reads one dish, newest first. A plain index on
    # `menu_item_id` would make that a scan-and-sort over a whole service's
    # movements for a busy dish; the composite serves the ORDER BY too.
    op.create_index(
        "ix_inventory_movements_item_time",
        "inventory_movements",
        ["menu_item_id", "created_at"],
    )
    op.create_index(
        "ix_inventory_movements_order_id", "inventory_movements", ["order_id"]
    )
    op.create_index(
        "ix_inventory_movements_created_at", "inventory_movements", ["created_at"]
    )


def downgrade() -> None:
    # ⚠️ THIS DROPS THE LEDGER, AND THE LEDGER IS THE ONLY RECORD OF WHERE A
    # DAY'S PREP WENT. Nothing else in the schema can reconstruct it — sales
    # could be rebuilt from `order_items`, but waste, top-ups and corrections
    # exist nowhere else. Downgrading past this revision is a deliberate loss of
    # kitchen history, not a neutral rollback.
    op.drop_index("ix_inventory_movements_created_at", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_order_id", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_item_time", table_name="inventory_movements")
    op.drop_index(
        "ix_inventory_movements_restaurant_id", table_name="inventory_movements"
    )
    op.drop_table("inventory_movements")

    op.drop_constraint("ck_item_portions_non_negative", "menu_items", type_="check")
    op.drop_column("menu_items", "sold_out_at")
    op.drop_column("menu_items", "portions_initial")
    op.drop_column("menu_items", "portions_remaining")
