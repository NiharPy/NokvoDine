"""PayU's standing-instruction bookkeeping goes; the gateway becomes Cashfree.

Revision ID: d51a9c73e604
Revises: c4f7e91b2d38
Create Date: 2026-09-14

HAND-WRITTEN, per README §56.

⚠️ THIS DROPS COLUMNS, WHICH THIS PROJECT OTHERWISE DOES NOT DO. It is safe for
exactly the reason `e41a7c9b8d35` gave for dropping Razorpay's, and only while
that reason holds: **PayU never took money.** No merchant credential was ever
set in Key Vault, no mandate was ever registered, no charge was ever collected.

⚠️ IF THAT IS EVER NOT TRUE, THIS MIGRATION LOSES MONEY DATA. Check before
running it anywhere not covered by the above — both must be 0:

    SELECT count(*) FROM subscriptions WHERE mandate_id IS NOT NULL;
    SELECT count(*) FROM subscription_charges WHERE gateway_payment_id IS NOT NULL;

`downgrade()` restores the SHAPE and cannot restore values, which is the honest
limit of reversing a drop.

WHAT GOES, AND WHY EACH ONE IS PayU'S AND NOT BILLING'S

    mandate_seq_no          UPI Autopay numbers each execution against a
                            mandate. Cashfree does its own sequencing.
    invoice_display_number  PayU required it on card pre-debit and ignored it
                            on UPI. Cashfree identifies a debit by
                            `(subscription_id, payment_id)` and wants neither.
    request_id              the id of the pre-debit NOTIFICATION, which was a
                            call we made. It is Cashfree's to make now.
    predebit_sent_at        the same call's bookkeeping. See `cashfree.charge`
    predebit_status         for why the LEAD TIME survives even though the call
                            does not.

⚠️ WHAT STAYS IS EVERYTHING THAT WAS NEVER PayU'S. `gateway`, `mandate_id`,
`mandate_txnid`, `next_debit_on`, the cycle counters and every paise column
describe a subscription, not a provider — which is what `e41a7c9b8d35` was
buying when it made `gateway` a value. This migration is the first withdrawal
on that, and it is deliberately small.
"""

import sqlalchemy as sa
from alembic import op

revision = "d51a9c73e604"
down_revision = "c4f7e91b2d38"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("mandate_seq_no")

    with op.batch_alter_table("subscription_charges") as batch:
        batch.drop_column("invoice_display_number")
        batch.drop_column("request_id")
        batch.drop_column("predebit_sent_at")
        batch.drop_column("predebit_status")

    # ⚠️ THE ROWS, NOT JUST THE DEFAULT. `gateway` is a VALUE — that is the
    # whole point of the column — so switching provider means updating the data
    # and not only the DDL. Every existing row is a subscription nobody ever
    # paid through, so there is no case where this rewrites a real PayU record.
    op.execute("UPDATE subscriptions SET gateway = 'cashfree' WHERE gateway = 'payu'")
    op.alter_column(
        "subscriptions",
        "gateway",
        server_default="cashfree",
        existing_type=sa.String(16),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.execute("UPDATE subscriptions SET gateway = 'payu' WHERE gateway = 'cashfree'")
    op.alter_column(
        "subscriptions",
        "gateway",
        server_default="payu",
        existing_type=sa.String(16),
        existing_nullable=False,
    )

    with op.batch_alter_table("subscription_charges") as batch:
        batch.add_column(
            sa.Column("predebit_status", sa.String(64), nullable=True)
        )
        batch.add_column(
            sa.Column("predebit_sent_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(sa.Column("request_id", sa.String(64), nullable=True))
        batch.add_column(
            sa.Column("invoice_display_number", sa.String(32), nullable=True)
        )

    with op.batch_alter_table("subscriptions") as batch:
        batch.add_column(
            sa.Column(
                "mandate_seq_no",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )
