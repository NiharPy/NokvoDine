"""Permission to market to a diner, per restaurant.

⚠️ NOBODY IS CONSENTED BY THIS MIGRATION, AND THAT IS THE POINT. There is no
backfill from `orders` and there must never be one: an order is not consent to
be marketed to, under DPDP or under Meta's rules. The table starts empty and
fills from the checkout tick and the one-time in-window ask.

The pair `(restaurant_id, wa_id)` is unique because it IS the identity — one
answer per diner per restaurant. `ON DELETE CASCADE` on the restaurant, because
a consent to hear from a restaurant that no longer exists is not a consent to
anything.
"""

import sqlalchemy as sa
from alembic import op

revision = "a3e5b81c7f42"
down_revision = "f2a7c41d9b06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "diner_marketing_consent",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "restaurant_id",
            sa.Integer(),
            sa.ForeignKey("restaurants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("wa_id", sa.String(32), nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_version", sa.Integer(), nullable=True),
        sa.Column(
            "source",
            sa.Enum(
                "checkout",
                "asked",
                "console",
                name="marketing_consent_source",
                native_enum=False,
            ),
            nullable=True,
        ),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "restaurant_id", "wa_id", name="uq_marketing_consent_restaurant_diner"
        ),
    )
    op.create_index(
        "ix_diner_marketing_consent_restaurant_id",
        "diner_marketing_consent",
        ["restaurant_id"],
    )
    op.create_index(
        "ix_marketing_consent_audience",
        "diner_marketing_consent",
        ["restaurant_id", "consented_at"],
    )
    # STOP arrives on a conversation, not on a campaign, so revoking has to
    # find every restaurant this diner ever agreed to.
    op.create_index(
        "ix_marketing_consent_wa_id", "diner_marketing_consent", ["wa_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_marketing_consent_wa_id", table_name="diner_marketing_consent")
    op.drop_index(
        "ix_marketing_consent_audience", table_name="diner_marketing_consent"
    )
    op.drop_index(
        "ix_diner_marketing_consent_restaurant_id",
        table_name="diner_marketing_consent",
    )
    op.drop_table("diner_marketing_consent")
