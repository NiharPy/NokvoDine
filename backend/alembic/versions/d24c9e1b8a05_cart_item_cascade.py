"""cart_items.menu_item_id: RESTRICT -> CASCADE

Revision ID: d24c9e1b8a05
Revises: c81b4f0a7e93
Create Date: 2026-09-01

⚠️ THIS FIXES A DISH THAT COULD NOT BE DELETED, AND IT FAILED AS A 500.

`cart_items.menu_item_id` was the only foreign key onto `menu_items` that
blocked. Every other reference had been thought about:

    order_items            SET NULL   an order is a bill; the line survives
    catalog_products       SET NULL
    menu_item_taste_edges  CASCADE
    menu_option_groups     CASCADE
    cart_items             RESTRICT   <- this one

So the moment any diner put a dish in a cart, the restaurant could no longer
delete it — `DELETE /api/menu/items/{id}` raised a ForeignKeyViolationError and
the console showed a 500 with nothing explaining why. It also made the
RESTAURANT undeletable, because deleting one cascades to its menu, which is how
this was found.

⚠️ CASCADE RATHER THAN SET NULL, AND THE ASYMMETRY WITH `order_items` IS
DELIBERATE. An order line is a historical record carrying its own snapshotted
name and price, so it must outlive the dish. A cart line is live working state
with no historical value, and one pointing at a withdrawn dish can never be
checked out — keeping it preserves nothing and blocks everything.

SET NULL was not available anyway: the column is NOT NULL, and `uq_cart_line` is
`(cart_id, menu_item_id, variant_key)`, so nulls would break the constraint that
stops one dish appearing twice in a cart.

⚠️ WHAT A DINER SEES. A dish withdrawn while it sat in their cart now disappears
from that cart rather than the restaurant being unable to withdraw it. The cart
recomputes from the lines that remain (`app/cart/service.py` totals from
`cart.items`), so the only visible effect is a line going away — which is the
truth, because the kitchen stopped selling it.
"""

from collections.abc import Sequence
from typing import Union

from alembic import op

revision: str = "d24c9e1b8a05"
down_revision: Union[str, Sequence[str], None] = "c81b4f0a7e93"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONSTRAINT = "cart_items_menu_item_id_fkey"


def upgrade() -> None:
    # Postgres has no ALTER CONSTRAINT for a delete rule; the constraint is
    # dropped and rebuilt. Cheap here — it is a foreign key, not an index — and
    # it takes a brief lock on `cart_items`, which holds nothing durable.
    op.drop_constraint(CONSTRAINT, "cart_items", type_="foreignkey")
    op.create_foreign_key(
        CONSTRAINT,
        "cart_items",
        "menu_items",
        ["menu_item_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    # ⚠️ REVERSING THIS RESTORES THE BUG. Kept because every migration here has
    # a downgrade and a missing one is worse than a documented one — but a
    # deployment that runs it will find dishes undeletable again.
    op.drop_constraint(CONSTRAINT, "cart_items", type_="foreignkey")
    op.create_foreign_key(
        CONSTRAINT,
        "cart_items",
        "menu_items",
        ["menu_item_id"],
        ["id"],
        ondelete="RESTRICT",
    )
