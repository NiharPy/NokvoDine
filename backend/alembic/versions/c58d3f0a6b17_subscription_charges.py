"""the subscription charge ledger, and the partial index that guards it

Revision ID: c58d3f0a6b17
Revises: e41a7c9b8d35
Create Date: 2026-09-12

HAND-WRITTEN, per README §56.

One row per ATTEMPT at one billing cycle. PayU refuses a reused `txnid`, so a
retry cannot edit the row it is retrying — modelling a cycle as one mutable row
would either lose what was tried or reuse an id PayU rejects. A cycle therefore
owns as many rows as it took, ordered by `attempt_no`.

⚠️ `uq_charge_live` IS THE THING THAT STOPS DOUBLE-BILLING, AND IT IS A
PARTIAL UNIQUE INDEX RATHER THAN APPLICATION CODE. At most one LIVE row per
(subscription, cycle), where live means anything not yet `failed`. Two
reconciler ticks racing, a webhook redelivered a day later, and a return POST
that overtook its own webhook cannot between them charge a restaurant twice for
the same month. The failed attempts that preceded a success do not collide,
because the predicate excludes them — which is what makes a retry legal and is
why this cannot be a plain UNIQUE(subscription_id, cycle_index).

⚠️ THE PREDICATE COVERS EVERY PRE-CAPTURE STATUS, AND AN EARLIER DRAFT OF THIS
MIGRATION DID NOT. Guarding only `captured` would have permitted two attempts
to be SUBMITTED to PayU; PayU would have debited the restaurant twice, and the
second capture would merely have failed to RECORD — leaving a database that
looked correct beside an owner's statement showing the money gone twice. The
row must be claimed before the money moves, so `scheduled`, `notified`,
`submitted` and `pending` collide as well.

This is `uq_wallet_entry_payment`'s lesson applied to subscriptions: the
application-level lookup handles the ordinary redelivery, the constraint wins the
race. See `app/api/wallet.py:apply_capture`, which says the same thing about the
wallet ledger.

⚠️ WRITTEN WITH BOTH DIALECT PREDICATES, AND THE SQLITE ONE IS NOT DECORATION.
The test suite builds this table in SQLite. A Postgres-only predicate would make
the guard absent from every test that claims to prove it holds, which is worse
than having no test. `postgresql_where` and `sqlite_where` render the same
clause; `tests/billing/test_charge_constraints.py` asserts it against real
Postgres as well, in the style of `tests/cart/test_postgres_constraints.py`.

Nothing here backfills. Existing subscriptions have collected nothing — see
§124 and the Razorpay note on the previous revision — so there is no history to
reconstruct, and inventing cycle rows for months nobody was charged for would
put fiction in a money ledger.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "c58d3f0a6b17"
down_revision: Union[str, Sequence[str], None] = "e41a7c9b8d35"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "subscription_charges",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "subscription_id",
            sa.Integer,
            sa.ForeignKey("subscriptions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # 1-based, bounded by `subscriptions.term_months`. Cycle 1 is collected
        # by the consent transaction itself, so the first row the reconciler
        # creates is normally cycle 2.
        sa.Column("cycle_index", sa.Integer, nullable=False),
        sa.Column("attempt_no", sa.Integer, nullable=False, server_default="1"),
        # Dates, not timestamps — the same reason `next_debit_on` is a date.
        sa.Column("period_start", sa.Date, nullable=True),
        sa.Column("period_end", sa.Date, nullable=True),
        sa.Column("amount_paise", sa.BigInteger, nullable=False),
        # Ours, sent to PayU as `txnid`. 25 characters at their end; the column
        # is wider so a prefix change does not need a migration.
        sa.Column("txnid", sa.String(32), nullable=False),
        # ⚠️ THE SAME VALUE GOES TO BOTH `pre_debit_SI` AND `si_transaction`,
        # which is why it is a column rather than something each call site
        # generates. Mandatory for card mandates; PayU ignores it for UPI.
        sa.Column("invoice_display_number", sa.String(32), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("predebit_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("predebit_status", sa.String(64), nullable=True),
        sa.Column("debit_on", sa.Date, nullable=False),
        sa.Column(
            "status", sa.String(32), nullable=False, server_default="scheduled"
        ),
        # PayU's `mihpayid` for this debit.
        sa.Column("gateway_payment_id", sa.String(64), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        # PayU's own words, verbatim, for whoever has to fix it.
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("txnid", name="uq_charge_txnid"),
        # ⚠️ PayU's id for the money. NULL until there is one, and Postgres
        # treats NULLs as distinct, so the many un-submitted rows do not
        # collide — which is exactly the behaviour `uq_topup_order` relies on.
        sa.UniqueConstraint("gateway_payment_id", name="uq_charge_payment"),
        sa.UniqueConstraint(
            "subscription_id", "cycle_index", "attempt_no", name="uq_charge_attempt"
        ),
    )

    op.create_index(
        "ix_subscription_charges_subscription_id",
        "subscription_charges",
        ["subscription_id"],
    )
    op.create_index(
        "ix_subscription_charges_debit_on", "subscription_charges", ["debit_on"]
    )
    # The reconciler's passes are all "rows in this status whose date has come".
    op.create_index(
        "ix_charges_status_debit", "subscription_charges", ["status", "debit_on"]
    )

    # ⚠️ THE MONEY GUARD. See the module docstring.
    #
    # ⚠️ THE PREDICATE IS WRITTEN OUT HERE, NOT IMPORTED FROM
    # `app/models/subscription.py`, EVEN THOUGH THE MODEL HOLDS THE SAME LIST.
    # A migration is a frozen record of what was done to a database on a date.
    # Importing the live tuple would make THIS revision build a different index
    # the day somebody adds a status to `ChargeStatus` — so a database migrated
    # last month and one migrated today would disagree while both claimed to be
    # at `c58d3f0a6b17`. Adding a status must be a NEW revision that recreates
    # the index deliberately, which is also the only way anyone reviews the
    # change to a money guard.
    #
    # `tests/billing/test_charge_ledger.py` asserts the model and the live
    # database agree, which is the check this duplication needs.
    live = "'scheduled', 'notified', 'submitted', 'pending', 'captured'"
    op.create_index(
        "uq_charge_live",
        "subscription_charges",
        ["subscription_id", "cycle_index"],
        unique=True,
        postgresql_where=sa.text(f"status IN ({live})"),
        sqlite_where=sa.text(f"status IN ({live})"),
    )


def downgrade() -> None:
    op.drop_index("uq_charge_live", "subscription_charges")
    op.drop_index("ix_charges_status_debit", "subscription_charges")
    op.drop_index("ix_subscription_charges_debit_on", "subscription_charges")
    op.drop_index("ix_subscription_charges_subscription_id", "subscription_charges")
    op.drop_table("subscription_charges")
