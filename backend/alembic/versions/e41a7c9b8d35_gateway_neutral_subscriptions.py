"""the subscription's gateway becomes a value, and the plans table goes

Revision ID: e41a7c9b8d35
Revises: b7d1e0c94a52
Create Date: 2026-09-12

HAND-WRITTEN, per README §56.

⚠️ THIS DROPS COLUMNS AND A TABLE, WHICH THIS PROJECT OTHERWISE DOES NOT DO.
It is safe here for one reason, and only while that reason holds: Razorpay was
never live. There is no account, `RAZORPAY_KEY_ID` has never been set, no
mandate was ever created and `plans` has never held a row — README §71.13 lists
the credentials as still required, which is the same fact from the other side.
So `razorpay_subscription_id` and `razorpay_short_url` are NULL on every row
that exists, and `plans` is empty everywhere.

⚠️ IF THAT IS EVER NOT TRUE, THIS MIGRATION LOSES MONEY DATA. Check before
running it anywhere that was not covered by the above:

    SELECT count(*) FROM subscriptions WHERE razorpay_subscription_id IS NOT NULL;
    SELECT count(*) FROM plans;

Both must be 0. The `downgrade()` below restores the SHAPE and cannot restore
values, which is the honest limit of reversing a drop.

⚠️ `gateway` IS A VALUE, NOT A COLUMN NAME, AND THAT IS THE POINT OF THE RENAME.
The old columns encoded the provider in their names, so switching provider meant
a migration like this one. Encoding it as data makes the next switch a row
change. PayU is the only value written today.

The `plans` table is dropped rather than emptied because PayU's
standing-instruction model has no remote plan object to name: `si_details`
carries the billing amount and cycle inline on the mandate. See
`app/models/plan.py`, which explains where the startup check it fed went.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "e41a7c9b8d35"
down_revision: Union[str, Sequence[str], None] = "b7d1e0c94a52"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # The unique index has to go before the column it covers.
    op.drop_index("ix_subscriptions_razorpay_subscription_id", "subscriptions")

    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("razorpay_subscription_id")
        batch.drop_column("razorpay_short_url")

        # ⚠️ NOT NULL WITH A SERVER DEFAULT, so the rows that already exist get
        # a truthful value rather than a NULL nobody can interpret. Every
        # subscription in existence is unmandated, and PayU is the gateway it
        # will be mandated on.
        batch.add_column(
            sa.Column(
                "gateway",
                sa.String(16),
                nullable=False,
                server_default="payu",
            )
        )

        # PayU's `authpayuid` — the `mihpayid` of the consent transaction, not a
        # separate id they mint. Unique because two subscriptions quoting one
        # mandate would debit the same owner for two restaurants.
        # ⚠️ NO `unique=True` HERE. Inside `batch_alter_table` that emits an
        # unnamed constraint, which alembic refuses ("Constraint must have a
        # name") — and an unnamed constraint could not be dropped again in
        # `downgrade()` anyway. The uniqueness arrives below as a named unique
        # index, which is also what `app/models/subscription.py` renders.
        batch.add_column(sa.Column("mandate_id", sa.String(64), nullable=True))
        # Our own txnid for that consent transaction. The only handle
        # `verify_payment` accepts, and what the return POST identifies itself
        # by — so it is stored, not derived.
        batch.add_column(sa.Column("mandate_txnid", sa.String(32), nullable=True))
        # card | upi | netbanking. ⚠️ Load-bearing: the pre-debit notification
        # is mandatory for cards and UPI, unnecessary for net banking, and
        # carries different fields for each. See `app/models/subscription.py`.
        batch.add_column(
            sa.Column("mandate_instrument", sa.String(32), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "mandate_registered_at", sa.DateTime(timezone=True), nullable=True
            )
        )
        # UPI Autopay numbers each execution against a mandate from 1.
        batch.add_column(
            sa.Column(
                "mandate_seq_no", sa.Integer, nullable=False, server_default="1"
            )
        )
        # ⚠️ A DATE, NOT A TIMESTAMP. A billing day is a day; storing an instant
        # invites two replicas in different offsets to disagree about which day
        # it is, and the answer decides whether a restaurant is charged twice.
        batch.add_column(sa.Column("next_debit_on", sa.Date, nullable=True))

    # ⚠️ UNIQUE, and named to match what the model renders. Two subscriptions
    # quoting one mandate would debit one owner for two restaurants.
    op.create_index(
        "ix_subscriptions_mandate_id", "subscriptions", ["mandate_id"], unique=True
    )
    op.create_index(
        "ix_subscriptions_mandate_txnid",
        "subscriptions",
        ["mandate_txnid"],
        unique=True,
    )
    # The reconciler's scheduling pass asks exactly this question.
    op.create_index(
        "ix_subscriptions_next_debit", "subscriptions", ["status", "next_debit_on"]
    )

    op.drop_table("plans")


def downgrade() -> None:
    # ⚠️ THE SHAPE COMES BACK, THE VALUES CANNOT. Nothing here can reinvent a
    # Razorpay subscription id, and nothing should pretend to.
    op.create_table(
        "plans",
        sa.Column("code", sa.String(32), primary_key=True),
        sa.Column("razorpay_plan_id", sa.String(64), nullable=True),
        sa.Column("razorpay_amount_paise", sa.BigInteger, nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.drop_index("ix_subscriptions_next_debit", "subscriptions")
    op.drop_index("ix_subscriptions_mandate_txnid", "subscriptions")
    op.drop_index("ix_subscriptions_mandate_id", "subscriptions")

    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("next_debit_on")
        batch.drop_column("mandate_seq_no")
        batch.drop_column("mandate_registered_at")
        batch.drop_column("mandate_instrument")
        batch.drop_column("mandate_txnid")
        batch.drop_column("mandate_id")
        batch.drop_column("gateway")
        batch.add_column(
            sa.Column("razorpay_subscription_id", sa.String(64), nullable=True)
        )
        batch.add_column(
            sa.Column("razorpay_short_url", sa.String(500), nullable=True)
        )

    op.create_index(
        "ix_subscriptions_razorpay_subscription_id",
        "subscriptions",
        ["razorpay_subscription_id"],
        unique=True,
    )
