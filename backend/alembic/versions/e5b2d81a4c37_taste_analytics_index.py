"""One composite index, for the restaurant-facing taste aggregates.

`diner_taste_edges` has a single-column index on `source_restaurant_id`
(`c7a41d9e05b2`) and a `(diner_id, last_observed_at)` composite. Both are right
for the read path §26 built: one diner at a time.

The aggregates in `app/taste/analytics.py` lead with `source_restaurant_id` and
then narrow by `node_key` and a time bound, on every load of a console page. The
single-column index gets them to the restaurant's rows and then scans.

⚠️ WRITTEN BY HAND, for `e0c9fb22d8a2`'s reason: `--autogenerate` still emits
twenty-odd unrelated operations in this repository, including two `drop_index`
calls the courier dispatcher depends on.

⚠️ NO MODEL CHANGE ACCOMPANIES THIS. The index exists for a query plan, not for
a constraint, so `app/models/taste.py` is deliberately untouched — declaring it
there as well would make the model and this revision two places to keep the same
index name true, for no behaviour either can enforce. `tests/taste/` asserts the
index exists rather than trusting either.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e5b2d81a4c37"
down_revision: Union[str, Sequence[str], None] = "d1f7c3a95e84"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_diner_taste_edges_analytics",
        "diner_taste_edges",
        ["source_restaurant_id", "node_key", "last_observed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_diner_taste_edges_analytics", table_name="diner_taste_edges")
