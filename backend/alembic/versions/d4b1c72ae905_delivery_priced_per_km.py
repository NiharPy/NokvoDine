"""The kitchen's own delivery fee becomes a rate per kilometre.

Revision ID: d4b1c72ae905
Revises: c81f4a27e6d3
Create Date: 2026-09-18

HAND-WRITTEN, per README §56. README §146 is the decision.

`restaurants.self_delivery_fee_paise` held ONE number that a diner paid whether
their door was 400 metres away or eight kilometres. It becomes
`self_delivery_per_km_paise`, a RATE: what a diner pays is that times the
straight-line distance from the kitchen, and the cap falls from ₹30 a delivery
to ₹10 a kilometre.

⚠️ **A RENAME, NOT A NEW COLUMN, AND THAT IS THE POINT.** Adding a second
column would leave a flat fee sitting in the table that every reader has to
remember not to charge — and the one reader that forgot would bill a diner
twice over. Renaming makes every reader in the application fail loudly until it
has been taught the new meaning, which is exactly the review this change wants.

⚠️ **EVERY EXISTING VALUE CHANGES MEANING, AND SOME BILLS MOVE WITH IT.** A
kitchen that charged ₹25 flat now charges ₹10/km (capped down from 25), so the
same order costs ₹10 at one kilometre and ₹40 at four. Nothing here can guess
what each kitchen would have chosen, and inventing a rate per restaurant from a
flat fee is arithmetic with no meaning behind it — the honest migration carries
the number across, caps it, and the console asks each kitchen to confirm a rate
they can now actually reason about. `SELF_DELIVERY_PER_KM_CAP_PAISE` bounds the
rate; `restaurants.delivery_radius_km` is what bounds the bill.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4b1c72ae905"
down_revision = "c81f4a27e6d3"
branch_labels = None
depends_on = None

#: `app/models/restaurant.py:SELF_DELIVERY_PER_KM_CAP_PAISE`, repeated rather
#: than imported. A migration is a historical record: it must keep doing what it
#: did today even after somebody raises the cap next year.
PER_KM_CAP_PAISE = 1_000


def upgrade() -> None:
    # `batch_alter_table` because `tests/delivery/` replays every revision on
    # SQLite, where a plain `ALTER ... RENAME COLUMN` only exists from 3.25 and
    # batch mode is what the rest of this directory already uses.
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "self_delivery_fee_paise",
            new_column_name="self_delivery_per_km_paise",
            existing_type=sa.BigInteger(),
            existing_nullable=True,
        )

    # CAPPED DOWN, NEVER UP. A NULL is left NULL — it means "never configured"
    # and the console is what asks — and a rate already under the cap is left
    # exactly as it was, so a kitchen charging ₹10 flat keeps the number it
    # chose and simply charges it per kilometre now.
    #
    # A comparison rather than `LEAST(...)`, which SQLite does not have.
    op.execute(
        sa.text(
            "UPDATE restaurants SET self_delivery_per_km_paise = :cap "
            "WHERE self_delivery_per_km_paise > :cap"
        ).bindparams(cap=PER_KM_CAP_PAISE)
    )


def downgrade() -> None:
    # The rename reverses; the capping does not. A restaurant that charged ₹25
    # flat and was capped to ₹10/km comes back as ₹10 flat, because the ₹25 is
    # not written down anywhere this migration can reach — `audit_log` holds
    # that history. Said plainly rather than pretended away: a downgrade of a
    # money column that silently restores a different number is worse than one
    # that admits what it lost.
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "self_delivery_per_km_paise",
            new_column_name="self_delivery_fee_paise",
            existing_type=sa.BigInteger(),
            existing_nullable=True,
        )
