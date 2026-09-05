"""restaurants.gallery_image_urls — five pictures besides the cover

Same shape and same reasoning as `6e8ee5b3c174` (restaurant tags): a bounded,
ordered JSON array, NOT NULL with a server default so existing rows are
backfilled by the database in one statement rather than a Python loop, and the
default then dropped because the application owns the value from here.

An empty array rather than NULL: every read does `r.gallery_image_urls or []`
anyway, and a column that is sometimes null and sometimes empty is two states
meaning one thing.

⚠️ `cover_image_url` IS LEFT EXACTLY AS IT IS. The cover is not migrated into
element zero of this array — it is the picture a kitchen is identified by, read
on its own by `components/dine/market/Cover.tsx`, and folding it into a
reorderable gallery would make a restaurant's identity change because somebody
dragged a photo. See the model column and README §87.

Revision ID: e7b2f4a91c60
Revises: d4c1b7e05f83
Create Date: 2026-09-05
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7b2f4a91c60"
down_revision: Union[str, Sequence[str], None] = "d4c1b7e05f83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(
            sa.Column(
                "gallery_image_urls",
                postgresql.JSONB(astext_type=sa.Text()).with_variant(
                    sa.JSON(), "sqlite"
                ),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )

    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column("gallery_image_urls", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("gallery_image_urls")
