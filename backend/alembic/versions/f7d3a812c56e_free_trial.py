"""Seven days of a plan, paid for by nobody.

Revision ID: f7d3a812c56e
Revises: e2c6b95a0d14
Create Date: 2026-09-17

HAND-WRITTEN, per README §56.

TWO NULLABLE COLUMNS, AND THE FIRST ONE IS THE WHOLE FEATURE

    subscriptions.trial_started_at   set once, NEVER cleared. Its presence is
                                     the entire enforcement of "one trial per
                                     restaurant" — `restaurant_id` is UNIQUE on
                                     this table, so the row IS the record.
    subscriptions.trial_ends_at      frozen at start, never recomputed from
                                     "started + 7 days": a window derived on
                                     every read moves when the constant does,
                                     and a restaurant mid-trial would gain or
                                     lose days because somebody edited a number.

⚠️ **NO ENUM MIGRATION FOR `trialing`, AND THAT IS VERIFIED RATHER THAN
ASSUMED.** `d5b83f1c9a47` established against the live database that
`Enum(native_enum=False)` creates NO CHECK constraint — SQLAlchemy 2.0 defaults
`create_constraint=False` — so there is nothing to drop and rebuild and no
Postgres enum type to ALTER. The column is a plain VARCHAR sized from the
longest member, which is `pending_mandate` at 15; `trialing` is 8 and fits in
what is already there. `c9f1e7b4a253` relied on the same fact for
`pending_payment`, and an earlier draft of THAT migration tried to rebuild a
constraint which does not exist.

⚠️ NOTHING IS BACKFILLED. Every existing subscription carries NULL, which is
exactly right: they have not used a trial, and they are also not owed one
retroactively.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f7d3a812c56e"
down_revision = "e2c6b95a0d14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("subscriptions") as batch:
        batch.add_column(
            sa.Column("trial_started_at", sa.DateTime(timezone=True))
        )
        batch.add_column(sa.Column("trial_ends_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("trial_ends_at")
        batch.drop_column("trial_started_at")
