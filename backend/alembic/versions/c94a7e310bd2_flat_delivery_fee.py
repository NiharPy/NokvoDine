"""restaurants.flat_delivery_fee — who absorbs the courier's price

Revision ID: c94a7e310bd2
Revises: b8d51f2ac407
Create Date: 2026-08-30

DEFAULT FALSE, which is exactly today's behaviour (README §51): the diner pays
the courier's quote and confirms when it went up. Nobody's billing changes on
deploy.

`server_default` as well as a Python default, because rows written by anything
that is not the ORM — `app/seed.py`, a migration, a psql session — would
otherwise land NULL and read as neither true nor false.
"""

from alembic import op
import sqlalchemy as sa

revision = "c94a7e310bd2"
down_revision = "b8d51f2ac407"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column(
            "flat_delivery_fee",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("restaurants", "flat_delivery_fee")
