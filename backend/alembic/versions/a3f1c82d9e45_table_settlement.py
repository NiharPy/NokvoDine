"""What settling a table's whole visit needs: three columns on the sitting.

HAND-WRITTEN, per README §56.

README §205. A dine-in round now reaches the kitchen unpaid and the whole visit
is paid for once, at the end, when staff hit Settle:

    table_sittings.settlement_txnid   the `tk…` id we minted for the gateway
    table_sittings.settled_at         when the money actually arrived
    table_sittings.settled_paise      what was billed, frozen

⚠️ **THE TXNID IS STORED RATHER THAN PARSED BACK OUT OF ITSELF.** `tk<id>-…`
encodes the sitting, so the webhook could read it straight off the string — and
then a forged `tk7-2610-deadbeef` would settle table 7 for nothing. Matching the
id we minted is what makes an incoming verdict provably ours; `orders.payment_txnid`
holds its `dk…` for the same reason and `apply_payment` looks it up, never
decodes it.

⚠️ **UNIQUE, BECAUSE THE WEBHOOK LOOKS A SITTING UP BY IT.** Two sittings sharing
a txnid is two tables one capture could settle, and the one it picked would be
whichever the query returned first.

⚠️ **`settled_paise` IS A FROZEN FIGURE AND `sittings.tab()` STAYS DERIVED.**
Those are not the same question. The tab is "what does this table owe right
now", which must follow the rounds and self-heal when one is cancelled — §190's
argument for deriving the ₹5 fee rather than stamping it, and the reason there
is no `fee_charged_order_id`. This column is "what did we actually ask them
for", which is a receipt: it has to say what the bill said even if a round is
voided afterwards. `orders.tax_included` is frozen beside the money it
describes on exactly this reasoning.

⚠️ **NOT BACKFILLED, AND NULL IS NOT "UNPAID".** Every sitting that closed
before §205 was settled round by round, so NULL here means "this visit was never
billed as a whole" — which is true of all of them and of every open table. The
tab, not this column, is what says whether money is owed.

Revision ID: a3f1c82d9e45
Revises: e4b7c91d5a26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a3f1c82d9e45"
down_revision = "e4b7c91d5a26"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "table_sittings",
        sa.Column("settlement_txnid", sa.String(64), nullable=True),
    )
    op.add_column(
        "table_sittings",
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "table_sittings", sa.Column("settled_paise", sa.Integer(), nullable=True)
    )
    # ⚠️ A NAMED INDEX, NOT `unique=True` ON THE `add_column`. §124 records
    # alembic refusing an unnamed constraint emitted that way — and one that
    # cannot be dropped again in `downgrade()` even if it were accepted.
    op.create_index(
        "uq_sitting_settlement_txnid",
        "table_sittings",
        ["settlement_txnid"],
        unique=True,
    )


def downgrade() -> None:
    # The gateway ids are not recoverable, and that is the honest cost of going
    # back: a capture arriving after this would find no sitting to settle and be
    # logged as unknown. Nothing is refunded by dropping a column.
    op.drop_index("uq_sitting_settlement_txnid", table_name="table_sittings")
    op.drop_column("table_sittings", "settled_paise")
    op.drop_column("table_sittings", "settled_at")
    op.drop_column("table_sittings", "settlement_txnid")
