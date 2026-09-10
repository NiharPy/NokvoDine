"""the kitchen's own address, in the parts a courier insists on

Revision ID: b7d1e0c94a52
Revises: a3f6b02c8d41
Create Date: 2026-09-11

Written from the same place picker that already set `latitude`/`longitude` —
it returns city, state and pincode too and the console was discarding them, so
a restaurant that had told us where it is still had to type its address again
to connect a courier. Nullable with no backfill: a restaurant that has not set
one keeps working exactly as it did. See README §113.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7d1e0c94a52"
down_revision: Union[str, Sequence[str], None] = "a3f6b02c8d41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(sa.Column("pickup_address", sa.String(length=400)))
        batch.add_column(sa.Column("city", sa.String(length=80)))
        batch.add_column(sa.Column("state", sa.String(length=80)))
        batch.add_column(sa.Column("postal_code", sa.String(length=12)))


def downgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("postal_code")
        batch.drop_column("state")
        batch.drop_column("city")
        batch.drop_column("pickup_address")
