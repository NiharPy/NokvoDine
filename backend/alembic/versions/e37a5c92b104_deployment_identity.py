"""deployment — the one row that says which environment this database is

Revision ID: e37a5c92b104
Revises: d24c9e1b8a05
Create Date: 2026-09-02

HAND-WRITTEN, per README §56.

⚠️ THE TABLE IS DELIBERATELY EMPTY AFTER THIS MIGRATION. A migration cannot know
which environment it is being run against — it is the same file on a laptop and
on the droplet — so stamping a value here would be guessing, and a wrong guess
is worse than none. The first process to boot claims an unclaimed database and
writes its own environment; every boot after that must agree with it or refuse
to start. See `app/core/deployment.py`.

That also makes this migration safe on an existing production database: it adds
an empty table, the next boot stamps it 'production' because that is what that
process is configured as, and nothing is interrupted.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "e37a5c92b104"
down_revision: Union[str, Sequence[str], None] = "d24c9e1b8a05"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "deployment",
        # ⚠️ SINGLETON BY PRIMARY KEY. Nothing writes an id other than 1, so a
        # second row is impossible rather than merely unexpected — two rows
        # would make "what is this database" a question with two answers.
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("environment", sa.String(16), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("deployment")
