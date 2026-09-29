"""Tax invoices and payouts outlive the restaurant they name.

HAND-WRITTEN, per README §56.

`invoices.restaurant_id` and `payouts.restaurant_id` move from `ON DELETE
CASCADE` to `ON DELETE SET NULL`, and both columns become nullable.

⚠️ **THIS FIXES A CONTRADICTION BETWEEN THE CODE AND A PUBLISHED POLICY, AND IT
WAS ALREADY WRITTEN DOWN ON BOTH SIDES.** `app/api/admin.py` says of the
cascade it is removing:

    "⚠️ DELETING A RESTAURANT DESTROYS ITS ISSUED TAX INVOICES, and that is
     worth reading twice before anyone presses the button. They are the only
     rows here that a tax authority may later ask for, and the series they
     belong to cannot be reconstructed from anything that survives."

while `app/legal/restaurant-deletion/v1.md` §4.1 promises the opposite, to
restaurants, in writing:

    "⚠️ Tax invoices issued under your GSTIN cannot be deleted on request.
     Indian GST law requires that record to be retained — currently up to 8
     years from the end of the relevant financial year."

That gap was survivable while the only deleter was a superadmin typing a slug.
README §182 adds one that runs unattended on a timer, 30 days after a
restaurant leaves. A scheduled job cannot ship on top of it.

⚠️ **AND SET NULL WORKS HERE ONLY BECAUSE `invoices` IS A SNAPSHOT.**
`app/models/invoice.py` copies `supplier_legal_name`, `supplier_trade_name`,
`supplier_address`, `supplier_gstin` and `supplier_state_code` onto every row at
issue — "A restaurant that later corrects its registered address must not
retroactively alter what this document said." So an invoice with no
`restaurant_id` still carries its whole supplier identity and is still a valid
document. Nulling the FK loses a join, not a fact. The same is true of
`payouts`, which freezes `amount_paise` at the moment it is computed.

⚠️ **AND FOUR CONSTRAINTS MOVE, NOT TWO, BECAUSE THERE IS A SECOND DOOR.**
`invoices.order_id` and `payout_items.order_id` cascade from `orders`, which
cascades from `restaurants` — so nulling the restaurant FK alone would still
destroy every invoice through the ORDER, and the promise above would be broken
by a path nobody was looking at. A test found that; reasoning about the
restaurant FK found only half of it.

⚠️ **`invoice_lines` IS NOT TOUCHED.** It has no link to `restaurants` or
`orders` at all and cascades one level down off `invoices`, which now survives
— so it survives with it, which is the whole point. A document whose lines were
deleted would be worse than no document.

⚠️ **NO DATA IS CHANGED.** Existing rows keep their `restaurant_id`. This alters
what happens to them WHEN a restaurant is deleted, and there is no restaurant
being deleted here.

⚠️ **THE UNIQUE SERIES CONSTRAINT STILL HOLDS.** `uq_invoice_series` is
`(restaurant_id, financial_year, number)`, and Postgres treats NULLs as
distinct — so orphaned invoices never collide with each other or with a live
restaurant's series. Rule 46(b)'s "consecutive, unique within a financial year,
per supplier" is about allocation, which only ever happens for a live
restaurant.

Revision ID: c7e2b95f8d41
Revises: b3f5d81a4c72
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c7e2b95f8d41"
down_revision = "b3f5d81a4c72"
branch_labels = None
depends_on = None


# ⚠️ NAMED EXPLICITLY RATHER THAN LOOKED UP. Postgres auto-names a foreign key
# `<table>_<column>_fkey`, and `alter_column` cannot change a delete rule — the
# constraint has to be dropped and recreated, which means knowing its name.
_FKS = (
    ("invoices", "invoices_restaurant_id_fkey", "restaurant_id", "restaurants"),
    ("payouts", "payouts_restaurant_id_fkey", "restaurant_id", "restaurants"),
    # ⚠️ **THE SECOND DOOR, AND WITHOUT IT THE FIRST ONE ACHIEVES NOTHING.**
    # `invoices.order_id` and `payout_items.order_id` both cascade from
    # `orders`, which cascades from `restaurants` — so a purge would destroy
    # every invoice through the ORDER even with `restaurant_id` nulled, and the
    # retention promise would be broken by a path nobody was looking at. A test
    # found this; reasoning about the restaurant FK alone did not.
    #
    # Safe for the same reason: both rows are snapshots. `app/models/invoice.py`
    # copies the description of every line "as it stood, NOT a foreign key to
    # the dish", and `payout_items.share_paise` is frozen when the batch is
    # built. Neither needs the order to still exist to be a complete record.
    ("invoices", "invoices_order_id_fkey", "order_id", "orders"),
    ("payout_items", "payout_items_order_id_fkey", "order_id", "orders"),
)


def upgrade() -> None:
    for table, constraint, column, referent in _FKS:
        # Nullable FIRST: a SET NULL rule on a NOT NULL column is a delete that
        # fails at runtime rather than a retention policy.
        op.alter_column(
            table, column, existing_type=sa.Integer(), nullable=True
        )
        op.drop_constraint(constraint, table, type_="foreignkey")
        op.create_foreign_key(
            constraint, table, referent, [column], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    # ⚠️ THE DOWNGRADE CANNOT RESTORE NOT NULL IF ANY ROW HAS BEEN ORPHANED, and
    # it does not try: it would have to either delete tax records or invent a
    # restaurant for them. The FK rule goes back; the column stays nullable.
    for table, constraint, column, referent in _FKS:
        op.drop_constraint(constraint, table, type_="foreignkey")
        op.create_foreign_key(
            constraint, table, referent, [column], ["id"], ondelete="CASCADE"
        )
