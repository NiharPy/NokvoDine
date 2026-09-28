"""One column: what this restaurant actually pays each month.

HAND-WRITTEN, per README §56.

Until now the subscription price was a module constant — `MONTHLY_PAISE`,
₹7,500 — and `app/models/plan.py` said why it was not a column: *"a column that
is the same on every row invites somebody to make it differ."* Somebody now
wants it to differ. A rep agrees a figure with the owner during onboarding,
anywhere from ₹2,500 to ₹7,500, and it is billed for the term.

⚠️ **NOT NULL, WITH THE OLD PRICE AS THE SERVER DEFAULT.** Every subscription
ever written on this platform was ₹7,500 a month, so stamping that on the
existing rows records what was true rather than guessing at it — the same
argument `a94f1c7d3e28` made for `fulfilment_mode` defaulting to `delivery`.
A nullable column would have added a fourth state, "written before the price
could vary", that every reader of an amount would have to interpret.

⚠️ **AND IT SITS ON `subscriptions`, NOT ON A PLAN TABLE.** The plans are a
closed table in code; two restaurants on the same plan may now pay different
amounts, which is a fact about two negotiations and not about the plan. The
billed row is the one that has to carry the billed number.

⚠️ **THE CEILING IS THE OLD PRICE, SO NOBODY CAN BE SIGNED UP FOR MORE THAN
THEY COULD HAVE BEEN BEFORE THIS RAN.** The range is enforced in
`app/api/admin.py` where the subscription is created, not here: a CHECK
constraint would also refuse the existing rows the day somebody lowered the
ceiling, which is a migration failing on history rather than on a bad write.

Revision ID: c5e8b21d7f03
Revises: b3d7f1a52c94
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c5e8b21d7f03"
down_revision = "b3d7f1a52c94"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column(
            "monthly_paise",
            sa.BigInteger(),
            nullable=False,
            server_default="750000",
        ),
    )


def downgrade() -> None:
    op.drop_column("subscriptions", "monthly_paise")
