"""The kitchen's own delivery fee becomes a rate per kilometre.

Revision ID: d4b1c72ae905
Revises: c81f4a27e6d3
Create Date: 2026-09-18

HAND-WRITTEN, per README §56. README §146 is the decision.

`restaurants.self_delivery_fee_paise` held ONE number that a diner paid whether
their door was 400 metres away or eight kilometres. This adds
`self_delivery_per_km_paise`, a RATE: what a diner pays is that times the
straight-line distance from the kitchen, and the cap falls from ₹30 a delivery
to ₹10 a kilometre.

⚠️ **IT ADDS A COLUMN AND LEAVES THE OLD ONE, WHICH IS NOT WHAT IT DID FIRST.**
The first version RENAMED, on the argument that a second column is a flat fee
sitting in the table for some future reader to charge by mistake. That argument
is real and it is outweighed by when this runs:

    scripts/deploy.sh / deploy.yml:   build -> MIGRATE -> up -d

The migration runs while the PREVIOUS release is still serving traffic. Every
`SELECT` that release makes against `restaurants` names `self_delivery_fee_paise`
explicitly — SQLAlchemy does not use `*` — so a rename is `UndefinedColumn` on
the diner ordering path, the console and the admin API for the whole window
between those two steps. And if the release then fails its readiness check, the
rollback restarts the OLD containers against the NEW schema, where that outage
is permanent: `deploy.yml` says so in as many words — *"the containers roll
back; the migration does not"*, so *"a schema change must stay
backward-compatible with the release before it"*.

⚠️ **THE OLD COLUMN IS THEREFORE LIVE-BUT-UNREAD FOR EXACTLY ONE RELEASE.**
Nothing in the application references it any more (`app/models/restaurant.py`
does not map it), and `SELF_DELIVERY_FEE_CAP_PAISE` is gone with it. Dropping it
is a one-line migration in the NEXT release, once no running container has ever
heard of it — see README §146, "Still to do".

⚠️ **THE BACKFILL CHANGES WHAT SOME DINERS PAY, AND NOTHING CAN AVOID THAT.** A
kitchen that charged ₹25 flat now charges ₹10/km (capped down from 25), so the
same order costs ₹10 at one kilometre and ₹40 at four. Deriving a rate from a
flat fee is arithmetic with no meaning behind it, so the honest migration copies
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
    op.add_column(
        "restaurants",
        sa.Column("self_delivery_per_km_paise", sa.BigInteger(), nullable=True),
    )

    # ⚠️ NULL STAYS NULL, AND 0 STAYS 0. NULL means "never configured" — the
    # console is what asks, and `app/delivery/pricing.py` charges nobody in the
    # meantime — while 0 is a deliberate choice of free delivery that must not
    # be re-asked. Copying a NULL as 0 would tell the console a decision had
    # been made and stop it ever prompting.
    #
    # CAPPED DOWN, NEVER UP: a rate already under the cap is left exactly as it
    # was, so a kitchen charging ₹8 keeps the number it chose and simply charges
    # it per kilometre now. A CASE rather than `LEAST(...)`, which SQLite does
    # not have — `tests/delivery/` replays every revision on SQLite.
    op.execute(
        sa.text(
            "UPDATE restaurants SET self_delivery_per_km_paise = CASE "
            "  WHEN self_delivery_fee_paise > :cap THEN :cap "
            "  ELSE self_delivery_fee_paise END "
            "WHERE self_delivery_fee_paise IS NOT NULL"
        ).bindparams(cap=PER_KM_CAP_PAISE)
    )


def downgrade() -> None:
    # ⚠️ A CLEAN REVERSAL, WHICH THE RENAME COULD NOT OFFER. `self_delivery_fee_paise`
    # was never touched on the way up, so it still holds every restaurant's
    # original flat fee — including the ones capped down to ₹10/km here. Dropping
    # the new column puts the previous release back exactly as it was, with
    # nothing lost and nothing to reconstruct.
    op.drop_column("restaurants", "self_delivery_per_km_paise")
