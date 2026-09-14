"""Campaigns and the audience frozen at payment.

⚠️ `campaign_recipients` IS THE PRICE AND THE SEND LIST AT ONCE. It is written
before the payment page opens, which is what stops a campaign being quoted on
one number and sent to another. Unique on `(campaign_id, wa_id)` so a freeze
that resumes after a crash cannot charge or message a diner twice.
"""

import sqlalchemy as sa
from alembic import op

revision = "c4f7e91b2d38"
down_revision = "b8d2f30a5c19"
branch_labels = None
depends_on = None

_STATUS = sa.Enum(
    "draft", "awaiting_payment", "paid", "sending", "sent", "cancelled", "failed",
    name="campaign_status", native_enum=False,
)
_RECIPIENT = sa.Enum(
    "pending", "sent", "skipped_opted_out", "skipped_capped", "failed",
    name="campaign_recipient_status", native_enum=False,
)


def upgrade() -> None:
    op.create_table(
        "campaigns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", _STATUS, nullable=False, server_default="draft"),
        sa.Column("shape_key", sa.String(32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("segment", sa.String(32), nullable=False, server_default="everyone"),
        sa.Column("segment_params", sa.String(300), nullable=True),
        sa.Column("segment_label", sa.String(200), nullable=True),
        sa.Column("recipients_quoted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("price_paise_each", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("txnid", sa.String(32), nullable=True),
        sa.Column("gateway_payment_id", sa.String(64), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credited_paise", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "credit_applied_paise", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("txnid", name="uq_campaign_txnid"),
    )
    op.create_index("ix_campaigns_restaurant_id", "campaigns", ["restaurant_id"])
    op.create_index("ix_campaigns_restaurant", "campaigns", ["restaurant_id", "id"])
    op.create_index("ix_campaigns_status", "campaigns", ["status", "id"])

    op.create_table(
        "campaign_recipients",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "campaign_id",
            sa.Integer(),
            sa.ForeignKey("campaigns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("wa_id", sa.String(32), nullable=False),
        sa.Column("name", sa.String(60), nullable=False, server_default="there"),
        sa.Column("status", _RECIPIENT, nullable=False, server_default="pending"),
        sa.Column("provider_message_id", sa.String(200), nullable=True),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("campaign_id", "wa_id", name="uq_campaign_recipient"),
    )
    op.create_index(
        "ix_campaign_recipients_campaign_id", "campaign_recipients", ["campaign_id"]
    )
    op.create_index(
        "ix_campaign_recipients_pending",
        "campaign_recipients",
        ["campaign_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_campaign_recipients_pending", table_name="campaign_recipients"
    )
    op.drop_index(
        "ix_campaign_recipients_campaign_id", table_name="campaign_recipients"
    )
    op.drop_table("campaign_recipients")
    op.drop_index("ix_campaigns_status", table_name="campaigns")
    op.drop_index("ix_campaigns_restaurant", table_name="campaigns")
    op.drop_index("ix_campaigns_restaurant_id", table_name="campaigns")
    op.drop_table("campaigns")
