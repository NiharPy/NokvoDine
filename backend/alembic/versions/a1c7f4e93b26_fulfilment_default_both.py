"""A new kitchen offers both, and an existing one is not touched.

HAND-WRITTEN, per README §56.

README §179 reverses §169's choice of default. `restaurants.fulfilment_modes`
now defaults to `both`, so a kitchen created from today is asked "delivery or
takeaway?" by its first diner, and one that does not do collection is set to
`delivery_only` during onboarding instead of being assumed into it.

⚠️ **THE DEFAULT ONLY, AND NO UPDATE ANYWHERE IN THIS FILE.** §169's reason for
choosing `delivery_only` was never about new rows — it was this, and it still
stands for every row already written:

    "A default of `both` would silently start asking every diner on the
     platform a question their restaurant never agreed to answer."

A column default applies to an INSERT that omits the column and to nothing else.
Altering it rewrites no rows, so every kitchen already on the platform keeps
exactly what it has, and any that wants collection turns it on deliberately
through `app/fulfilment.py` — which is what `a94f1c7d3e28` promised when it said
"nothing changes for anybody until somebody sets a value". That promise is kept
here; what changes is only which way the NEXT kitchen has to opt.

⚠️ **AND A DATA MIGRATION HERE WOULD BE THE PRODUCT CHANGE §169 REFUSED,
SMUGGLED IN AS A MIGRATION DEFAULT — THE EXACT WORDS THAT FILE USED.** If every
existing kitchen should offer collection, that is somebody deciding it per
kitchen, with the CLI, one approval at a time. It is not a line of SQL here.

Revision ID: a1c7f4e93b26
Revises: d7a4c92e1b58
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a1c7f4e93b26"
down_revision = "d7a4c92e1b58"
branch_labels = None
depends_on = None


# Mirrors the model and `a94f1c7d3e28`: every enum in this schema is a VARCHAR.
# `existing_type` is required by `alter_column` and must match what is there, or
# the ALTER would rewrite the column type as a side effect of changing a default.
_MODES = sa.Enum(
    "delivery_only",
    "takeaway_only",
    "both",
    name="fulfilment_modes",
    native_enum=False,
)


def upgrade() -> None:
    op.alter_column(
        "restaurants",
        "fulfilment_modes",
        existing_type=_MODES,
        existing_nullable=False,
        server_default="both",
    )


def downgrade() -> None:
    op.alter_column(
        "restaurants",
        "fulfilment_modes",
        existing_type=_MODES,
        existing_nullable=False,
        server_default="delivery_only",
    )
