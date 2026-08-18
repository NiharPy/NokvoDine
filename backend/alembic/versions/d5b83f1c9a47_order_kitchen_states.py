"""order kitchen states: preparing, out_for_delivery

Revision ID: d5b83f1c9a47
Revises: c7a41d9e05b2
Create Date: 2026-08-18

`OrderStatus` gained `preparing` and `out_for_delivery`. With only
new/completed/cancelled the honest answer to "where's my order" was "it has been
received" until it was marked done, which is no answer at all for food.

The only schema change this needs is a wider column. `Enum(native_enum=False)`
sizes its VARCHAR from the longest member name — 9 for "completed"/"cancelled",
16 for "out_for_delivery" — and, verified against the live database, creates **no
CHECK constraint** (SQLAlchemy 2.0 defaults `create_constraint=False`). So there
is no constraint to drop and recreate, and no Postgres enum type to ALTER.

Existing rows are untouched: `new` and `completed` keep their meaning exactly,
and no backfill is implied. An order sitting at `new` has genuinely not been
started by the kitchen — that is what `new` already meant.

Widening a varchar is a metadata-only change in Postgres, so this takes no table
rewrite and no long lock.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd5b83f1c9a47'
down_revision: Union[str, Sequence[str], None] = 'c7a41d9e05b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATES = ('new', 'preparing', 'out_for_delivery', 'completed', 'cancelled')
_OLD_STATES = ('new', 'completed', 'cancelled')


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column(
        'orders', 'status',
        existing_type=sa.String(length=9),
        type_=sa.Enum(*_STATES, name='order_status', native_enum=False),
        existing_nullable=False,
    )


def downgrade() -> None:
    """Downgrade schema.

    Narrowing the column would fail on any row holding one of the new states, so
    those are folded back to the nearest old meaning first: a `preparing` or
    `out_for_delivery` order is in flight and has not been delivered, which is
    what `new` meant before this revision. Lossy, and unavoidable — the states
    it is discarding did not exist to be represented.
    """
    op.execute(
        "UPDATE orders SET status = 'new' "
        "WHERE status IN ('preparing', 'out_for_delivery')"
    )
    op.alter_column(
        'orders', 'status',
        existing_type=sa.Enum(*_STATES, name='order_status', native_enum=False),
        type_=sa.Enum(*_OLD_STATES, name='order_status', native_enum=False),
        existing_nullable=False,
    )
