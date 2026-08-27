"""login codes

One-time sign-in codes sent to a restaurant owner's WhatsApp.

WHY THIS EXISTS. `restaurants.owner_phone` was captured for exactly this — its
model comment says so — and it became the only option on 2026-08-27, when the
App Dashboard showed that NOKVO Dine's Facebook Login for Business
configurations may only request business permissions. `public_profile` is not
selectable, so there is no identity-only Facebook sign-in to build.

KEYED BY PHONE, NOT BY ACCOUNT. A code is requested before anybody has proved
who they are, so the row records the number it was sent to. Which account that
becomes is resolved at verification from `restaurants.owner_phone`, never from
anything the caller sent.

The code is not stored — `code_hash` is an HMAC keyed with the app secret. What
actually protects a six-digit code is on the same row: `expires_at` and
`attempts`.

Revision ID: 071fb6f39c1a
Revises: a2e8b14d6763
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '071fb6f39c1a'
down_revision: Union[str, Sequence[str], None] = 'a2e8b14d6763'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "login_codes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"],
                                ondelete="CASCADE"),
    )
    # Every request and every verification looks a row up by phone; the resend
    # limit and the expiry sweep both order by time.
    op.create_index("ix_login_codes_phone", "login_codes", ["phone"])
    op.create_index("ix_login_codes_restaurant_id", "login_codes",
                    ["restaurant_id"])
    op.create_index("ix_login_codes_expires_at", "login_codes", ["expires_at"])
    op.create_index("ix_login_codes_created_at", "login_codes", ["created_at"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_login_codes_created_at", table_name="login_codes")
    op.drop_index("ix_login_codes_expires_at", table_name="login_codes")
    op.drop_index("ix_login_codes_restaurant_id", table_name="login_codes")
    op.drop_index("ix_login_codes_phone", table_name="login_codes")
    op.drop_table("login_codes")
