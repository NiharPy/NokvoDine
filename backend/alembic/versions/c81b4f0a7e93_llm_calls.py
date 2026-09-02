"""llm_calls — what each model call cost and how long it took

Revision ID: c81b4f0a7e93
Revises: b6f1e83c07d4
Create Date: 2026-09-01

HAND-WRITTEN, per README §56.

⚠️ THERE IS NO COLUMN FOR THE PROMPT OR THE REPLY, AND THAT IS THE DESIGN. See
`app/models/llm_call.py`: everything this table answers — spend by model, spend
by intent, latency, how often a 429 pushes a turn onto a costlier tier — needs
counts and durations and none of the words. On `/dine` those words are a diner's
food preferences and sometimes their address, and a table holding them would
undo what §33 spends its effort on.

There is likewise no `wa_id` and no session id: cost analysis works over
`(model, intent, day)`, and attributing spend to a named person is a different
product with different consent.

`restaurant_id` is ON DELETE SET NULL so a month's cost history is not destroyed
by a restaurant leaving the platform — the same reason `notifications` and
`processed_messages` are nulled rather than cascaded.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "c81b4f0a7e93"
down_revision: Union[str, Sequence[str], None] = "b6f1e83c07d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("deployment", sa.String(64), nullable=False),
        sa.Column("intent", sa.String(48), nullable=True),
        sa.Column("source", sa.String(24), nullable=True),
        sa.Column("router_latency_ms", sa.Float, nullable=True),
        sa.Column("completion_latency_ms", sa.Float, nullable=True),
        # ⚠️ NULLABLE, AND NULL MEANS "NOT REPORTED" RATHER THAN ZERO. Every
        # call made before `stream_options: {include_usage: true}` returned no
        # usage at all, and summing zeros for those would understate a month's
        # spend while looking complete.
        sa.Column("prompt_tokens", sa.Integer, nullable=True),
        sa.Column("completion_tokens", sa.Integer, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="ok"),
        sa.Column(
            "fell_back", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "restaurant_id",
            sa.Integer,
            sa.ForeignKey("restaurants.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_llm_calls_created_at", "llm_calls", ["created_at"])
    op.create_index("ix_llm_calls_restaurant_id", "llm_calls", ["restaurant_id"])
    op.create_index(
        "ix_llm_calls_created_model", "llm_calls", ["created_at", "model"]
    )


def downgrade() -> None:
    op.drop_index("ix_llm_calls_created_model", table_name="llm_calls")
    op.drop_index("ix_llm_calls_restaurant_id", table_name="llm_calls")
    op.drop_index("ix_llm_calls_created_at", table_name="llm_calls")
    op.drop_table("llm_calls")
