"""Who pays NOKVO's ₹7.50 per-order fee — the diner, or the restaurant.

HAND-WRITTEN, per README §56.

Two boolean columns, both `NOT NULL DEFAULT false`:

    restaurants.fee_borne_by_restaurant   the switch the owner flips
    orders.fee_borne_by_restaurant        what was true when this order was paid

⚠️ **FALSE IS THE CURRENT BEHAVIOUR, AND A DEFAULT OF TRUE WOULD BE A PRICE CUT
NOBODY AGREED TO.** Every restaurant on the platform passes the fee to diners
today, and every order ever placed charged it. `server_default` of `false`
means this migration changes nothing about any existing row or any order placed
the minute after it runs — the behaviour changes only when an owner chooses it
in the console.

⚠️ **NOT NULL, DELIBERATELY, AND ON `orders` TOO.** A nullable flag would make
every downstream branch three-valued — and the branches here decide whether a
diner is shown a charge and whether a refund is docked ₹7.50. "We don't know
who paid the fee" is not a state this feature can afford to have; the same
reasoning `orders.service_paise` and `orders.fulfilment_mode` both state.

⚠️ **THE ORDERS COLUMN IS A SNAPSHOT, NOT A DENORMALISATION.** It is the same
kind of column as `orders.tax_included`: the restaurant's flag is today's
answer, and an issued receipt must describe the bill that was actually paid. An
owner who switches the fee onto themselves next week must not retroactively
rewrite what last week's diners were charged, and reading through to
`restaurants` at render time would do exactly that.

⚠️ **NO MONEY COLUMN CHANGES, WHICH IS THE POINT.** `orders.service_paise`
stays NOKVO's revenue on every order, and `restaurant_share_paise()` stays
`total − service` — so a kitchen bearing the fee absorbs it because its
`total_paise` simply never contained it. The settlement, payout and Easy Split
arithmetic is untouched by this revision.

Revision ID: b2e87a4f16d9
Revises: a1f93c7d2e68
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b2e87a4f16d9"
down_revision = "a1f93c7d2e68"
branch_labels = None
depends_on = None

_TABLES = ("restaurants", "orders")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "fee_borne_by_restaurant",
                sa.Boolean(),
                nullable=False,
                # ⚠️ THE SERVER DEFAULT IS WHAT BACKFILLS THE EXISTING ROWS.
                # A NOT NULL column added without one is refused on a
                # non-empty table, and `orders` is the largest table here —
                # this is a metadata-only change in Postgres 11+, not a
                # rewrite, so it does not lock the order board.
                server_default=sa.text("false"),
            ),
        )


def downgrade() -> None:
    # ⚠️ THIS LOSES WHICH ORDERS THE KITCHEN PAID THE FEE ON, and that is not
    # recoverable from anything else: `service_paise` is ₹7.50 either way, and
    # the only other evidence is whether `total_paise` happens to be ₹7.50
    # short of `subtotal + tax + delivery` — which is arithmetic, not a record.
    # Receipts reprinted after a downgrade would show a fee those diners were
    # never charged.
    for table in _TABLES:
        op.drop_column(table, "fee_borne_by_restaurant")
