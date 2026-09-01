"""marketplace: restaurant cover image, and an index for the radius box

Revision ID: a3d6e02f71b8
Revises: e5b2d81a4c37
Create Date: 2026-09-01

HAND-WRITTEN, like every migration in this repo. README §56 records why
`--autogenerate` is unusable here: it emits ~20 unrelated operations including
`drop_index('ix_deliveries_order')`, and reviewing that diff for the two lines
that matter costs more than writing them.

TWO CHANGES, ONE FEATURE (README §64).

1. `restaurants.cover_image_url` — the photograph a kitchen is shown by on the
   marketplace. Nullable, so every existing row is already correct.

2. `ix_restaurants_coords` — a composite on (latitude, longitude).

   ⚠️ THE INDEX IS THE POINT, not housekeeping. `/api/discovery/market` finds
   candidates with a bounding-box predicate on those two columns, and it is the
   busiest read path in the product AND the only one with no login in front of
   it. Nothing indexes them today: `latitude` and `longitude` have carried no
   index since they were added, because until now they were only ever read off a
   row somebody had already found by other means. A box scan over the whole
   restaurant table on every page load is the version of this feature that gets
   turned off in a month.

   Partial indexes would be tighter — most of the table will eventually have
   coordinates, so `WHERE latitude IS NOT NULL` buys little — and they are not
   portable to the SQLite the offline suite runs on. Plain composite.
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3d6e02f71b8"
down_revision: Union[str, Sequence[str], None] = "e5b2d81a4c37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column("cover_image_url", sa.String(length=500), nullable=True),
    )
    op.create_index(
        "ix_restaurants_coords",
        "restaurants",
        ["latitude", "longitude"],
    )


def downgrade() -> None:
    op.drop_index("ix_restaurants_coords", table_name="restaurants")
    op.drop_column("restaurants", "cover_image_url")
