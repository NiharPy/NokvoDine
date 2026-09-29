"""Leaving: four columns that record an owner's decision to go.

HAND-WRITTEN, per README §56.

README §182 gives an owner a Cancel plan button. Four nullable columns on
`subscriptions` carry the whole of it:

    cancel_requested_at   when they pressed it, and the balance was paid
    cancel_effective_on   the date service stops — always this term's end
    ended_at              when the term ended and the kitchen shut
    cancellation_reason   free text, if they said

⚠️ **ALL FOUR ARE NULLABLE WITH NO SERVER DEFAULT, AND THAT IS THE
COMPATIBILITY STORY.** NULL means "not leaving", which is true of every row
that exists when this runs. Nothing is backfilled and no status is
reinterpreted — `a94f1c7d3e28` made the same argument for `fulfilment_modes`,
and `c5e8b21d7f03` for `monthly_paise`.

⚠️ **AND `status` IS DELIBERATELY UNTOUCHED HERE.** `SubscriptionStatus` already
carries `cancelled`; until now nothing ever wrote it. This migration does not
write it either. The column that changes when somebody cancels is
`cancel_requested_at`, and `status` does not move until the term actually ends
— because `Subscription.has_priority` requires `status is active`, and a
restaurant that has paid for this term keeps what it paid for.

⚠️ **`cancellation_reason` IS `String(200)`, NOT AN ENUM.** `orders
.cancellation_reason` is the same shape after a production incident: typing it
as the five-value `RejectionReason` 500ed the whole order board, because three
of its four writers are machine-generated sentences rather than enum members.
The same mix is ahead of this column. Settled here rather than by analogy later.

Revision ID: b3f5d81a4c72
Revises: a1c7f4e93b26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b3f5d81a4c72"
down_revision = "a1c7f4e93b26"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column("cancel_effective_on", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column("cancellation_reason", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column("cancel_txnid", sa.String(length=32), nullable=True),
    )
    # ⚠️ UNIQUE, FOR `uq_charge_txnid`'S REASON. This id is what a Cashfree
    # webhook is matched back to, and two subscriptions sharing one would let a
    # single payment end the wrong restaurant's plan.
    op.create_unique_constraint(
        "uq_subscription_cancel_txnid", "subscriptions", ["cancel_txnid"]
    )
    # ⚠️ PARTIAL, AND ON THE COLUMN THE SWEEPER ACTUALLY FILTERS BY. Both passes
    # of `app/billing/cancellation.py` scan for the few rows that are leaving,
    # every 15 minutes, forever. Almost every row is NULL here — a plain index
    # would carry the whole table to find none of it.
    op.create_index(
        "ix_subscriptions_cancel_effective",
        "subscriptions",
        ["cancel_effective_on"],
        postgresql_where=sa.text("cancel_effective_on IS NOT NULL"),
    )
    op.create_index(
        "ix_subscriptions_ended",
        "subscriptions",
        ["ended_at"],
        postgresql_where=sa.text("ended_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_subscriptions_ended", table_name="subscriptions")
    op.drop_index("ix_subscriptions_cancel_effective", table_name="subscriptions")
    op.drop_constraint(
        "uq_subscription_cancel_txnid", "subscriptions", type_="unique"
    )
    op.drop_column("subscriptions", "cancel_txnid")
    op.drop_column("subscriptions", "cancellation_reason")
    op.drop_column("subscriptions", "ended_at")
    op.drop_column("subscriptions", "cancel_effective_on")
    op.drop_column("subscriptions", "cancel_requested_at")
