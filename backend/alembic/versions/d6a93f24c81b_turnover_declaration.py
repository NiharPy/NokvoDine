"""Record whether a restaurant declares turnover above the GST threshold.

⚠️ A DECLARATION, NOT A MEASUREMENT. NOKVO cannot see a restaurant's books. It
can ask, record the answer, and refuse to onboard somebody who says yes without
a GSTIN — which is what `RestaurantCreate` now does.

Nullable, because every restaurant onboarded before the question existed has no
answer and inventing one would be worse than admitting that.

Revision ID: d6a93f24c81b
Revises: c5f28d1b7a94
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d6a93f24c81b"
down_revision = "c5f28d1b7a94"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column("turnover_above_threshold", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("restaurants", "turnover_above_threshold")
