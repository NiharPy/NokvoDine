"""restaurant tags

What a kitchen calls itself, in its own words — "hyderabadi", "tiffin",
"late-night", "pure-veg".

WHY A SECOND FIELD WHEN `cuisine` EXISTS. `cuisine` is one string, and a
restaurant is rarely one thing. A place doing Hyderabadi biryani, morning
tiffin and late hours has three facts and one column, so two go unsaid — and a
diner searching for either never finds it. `app/api/discovery.py` reads this
alongside name, cuisine and delivery area, so the column has a consumer from
the commit that adds it rather than waiting for one.

Same shape as `menu_items.tags`: JSON in SQLite, JSONB in Postgres, matched by
casting to text. Defaults to an empty array, so every existing restaurant is
unchanged and no discovery result moves until somebody types a tag.

Bounded in `app/schemas/admin.py` (12 tags, 24 characters) rather than here —
an unbounded array on this column is an unbounded `ilike` haystack on the path
a diner waits on.

Revision ID: 6e8ee5b3c174
Revises: 39abd1e38b90
Create Date: 2026-08-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '6e8ee5b3c174'
down_revision: Union[str, Sequence[str], None] = '39abd1e38b90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # NOT NULL with a server default, so existing rows are backfilled by the
    # database in one statement rather than a Python loop — then the default is
    # dropped, because the application owns the value from here. Same pattern
    # as `5ae8e42c1bfb`'s `users.role`.
    #
    # An empty array rather than NULL: every read does `r.tags or []` anyway,
    # and a column that is sometimes null and sometimes empty is two states
    # meaning one thing.
    with op.batch_alter_table("restaurants") as batch:
        batch.add_column(
            sa.Column(
                "tags",
                postgresql.JSONB(astext_type=sa.Text()).with_variant(
                    sa.JSON(), "sqlite"
                ),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )

    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column("tags", server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("restaurants") as batch:
        batch.drop_column("tags")
