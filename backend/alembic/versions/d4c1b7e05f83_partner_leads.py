"""partner_leads — the join-the-network form's table

⚠️ THIS MIGRATION MERGES TWO HEADS AS WELL AS ADDING A TABLE, exactly as
`9a5651f6a8ac_drop_password_hash.py` did for the same reason (README §76.5).
`alembic/versions` had two unmerged heads going into this change —
`9a5651f6a8ac` (drop_password_hash) and `b8d51f2ac407` (pending_quote, branched
off `a3e17f4c82b9` before that merge landed) — so `alembic upgrade head` in
`scripts/deploy.sh` was one deploy away from failing with "Multiple head
revisions are present". Nothing had run after both, so nothing had noticed.
`down_revision` is therefore a tuple: a merge, not a pick.

Revision ID: d4c1b7e05f83
Revises: 9a5651f6a8ac, b8d51f2ac407
Create Date: 2026-09-04
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4c1b7e05f83"
down_revision: Union[str, Sequence[str], None] = ("9a5651f6a8ac", "b8d51f2ac407")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "partner_leads",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_name", sa.String(length=160), nullable=False),
        sa.Column("owner_name", sa.String(length=120), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=False),
        sa.Column("area", sa.String(length=160), nullable=False),
        sa.Column("cuisine", sa.String(length=160), nullable=True),
        sa.Column("daily_orders", sa.String(length=40), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        # ⚠️ A CHECKED VARCHAR, NOT A POSTGRES ENUM TYPE — `native_enum=False`
        # on the model. A native enum would make every future status a
        # `CREATE TYPE ... ALTER TYPE` dance, and it cannot be rolled back
        # inside a transaction on older servers. The check constraint gives the
        # same guarantee at the same cost to a writer.
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="new",
        ),
        sa.Column("rep_notes", sa.Text(), nullable=True),
        sa.Column(
            "source", sa.String(length=40), nullable=False, server_default="partners_page"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('new', 'contacted', 'onboarded', 'declined')",
            name="ck_partner_leads_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_partner_leads_phone", "partner_leads", ["phone"])
    op.create_index("ix_partner_leads_status", "partner_leads", ["status"])
    op.create_index(
        "ix_partner_leads_status_created", "partner_leads", ["status", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_partner_leads_status_created", table_name="partner_leads")
    op.drop_index("ix_partner_leads_status", table_name="partner_leads")
    op.drop_index("ix_partner_leads_phone", table_name="partner_leads")
    op.drop_table("partner_leads")
