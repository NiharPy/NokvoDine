"""A half-finished onboarding, parked so a rep can come back to it.

Revision ID: b7e4c1a90f33
Revises: a3f1c82d9e45
Create Date: 2026-10-10

HAND-WRITTEN, per README §56.

ONE NEW TABLE AND NOTHING ELSE TOUCHED.

⚠️ **NOTHING HERE POINTS AT A RESTAURANT, AND THAT IS NOT AN OMISSION.** A draft
is pre-creation by definition — there is no restaurant yet, which is the whole
reason the row exists. `app/kyc/staging.py` rejected a drafts table for
DOCUMENTS precisely because a nullable `restaurant_id` on that table was the
wrong shape; this table has no such column to be nullable.

⚠️ **`payload` IS JSON AND HOLDS NO BANK DETAILS.** The browser strips them
before saving and `models/onboarding_draft.scrub` strips them again on the way
in, so an account number cannot reach this column even from a hand-rolled
request. Nothing in this migration enforces that — it is a boundary rule, not a
constraint — but a reader wondering why a settlement account is absent from a
parked onboarding should find the answer here too.

⚠️ `JSONColumn` RATHER THAN `JSONB`, matching `admin_audit_log.detail` and
`cart_items.customizations`: the offline suite runs on SQLite and the type
resolves per dialect. A `JSONB` literal here would make this migration
un-runnable in tests, which is where it is exercised.

⚠️ **THE DOWNGRADE DROPS REAL WORK, AND SAYS SO.** Every parked visit goes with
it — a rep's twenty minutes in a restaurant, times however many drafts exist.
There is nothing to preserve them INTO (they are pre-restaurant by design), so
the drop is honest rather than lossless. Deliberate, and worth reading twice
before running on anything but a test database.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.core.db import JSONColumn

revision = "b7e4c1a90f33"
down_revision = "a3f1c82d9e45"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "onboarding_drafts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            # CASCADE: a deleted staff account's parked drafts are of no use to
            # anybody, and a row pointing at nobody is worse than no row.
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Defaults server-side as well as in the mapper, so a row inserted by
        # anything other than SQLAlchemy is still well-formed.
        sa.Column("name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column(
            "step", sa.String(length=32), nullable=False, server_default="business"
        ),
        sa.Column("payload", JSONColumn, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    # The list is "my drafts, newest first", which is this index exactly.
    op.create_index(
        "ix_onboarding_drafts_created_by_user_id",
        "onboarding_drafts",
        ["created_by_user_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_onboarding_drafts_created_by_user_id", "onboarding_drafts")
    op.drop_table("onboarding_drafts")
