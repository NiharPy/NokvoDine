"""Every restaurant delivers with its own rider. No third party, anywhere.

Revision ID: c81f4a27e6d3
Revises: b5e9d47c31a8
Create Date: 2026-09-17

HAND-WRITTEN, per README §56. README §145 is the decision.

⚠️ **THIS MIGRATION IS HALF OF A CHANGE AND IS USELESS ALONE.** The other half
is `settings.delivery_providers_enabled = []`, which is what actually takes
couriers out of rotation (`app/delivery/registry.py:75`). They must land in the
SAME deploy, and this is why:

    `OrderService._queue_delivery` returns early when no courier account is
    usable, and `self_delivery.runs.offer` returns early when the restaurant is
    not on `self_delivery`. A restaurant sitting between the two — couriers
    gone, switch still false — matches NEITHER. Its food is cooked, nobody is
    assigned to carry it, and no `deliveries` row and no `delivery_runs` row is
    written, so the failure is invisible in the console as well.

Flipping the config first and migrating afterwards puts every restaurant on the
platform through that window. Hence one deploy, migration first — which is the
order `scripts/deploy.sh` already runs things in.

⚠️ **IT REFUSES RATHER THAN ASSUMES, TWICE.** A data migration that silently
did the right thing on today's empty tables would do the wrong thing on the day
somebody ran it against a database that was not empty. Both guards below raise,
and both name the human step that clears them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c81f4a27e6d3"
down_revision = "b5e9d47c31a8"
branch_labels = None
depends_on = None

#: `app/models/restaurant.py:SELF_DELIVERY_FEE_CAP_PAISE`, repeated rather than
#: imported. A migration is a historical record: it must keep doing what it did
#: today even after somebody raises the cap next year.
FEE_CAP_PAISE = 3_000

#: Delivery states that mean real food is in the hands of, or promised to, a
#: third party right now. `app/models/delivery.py`.
LIVE_DELIVERY = ("pending", "quoted", "booked", "assigned", "picked_up")


def upgrade() -> None:
    bind = op.get_bind()

    # ⚠️ GUARD ONE: PREPAID MONEY. §58 made the delivery wallet prepaid and
    # `app/api/courier.py:set_mode` refuses to switch a restaurant in-house
    # while it holds anything, on the reasoning that the balance is committed
    # to couriers and a kitchen spends it down first. That reasoning ends here:
    # with no couriers there is nothing left to spend it on, so a positive
    # balance is no longer money-in-advance, it is money owed back.
    #
    # Refunding it is a decision about somebody's money and a payout this
    # migration has no business making at 3am inside a deploy. So it stops.
    owed = bind.execute(
        sa.text(
            "SELECT count(*), coalesce(sum(balance_paise), 0) "
            "FROM delivery_wallets WHERE balance_paise > 0"
        )
    ).one()
    if owed[0]:
        raise RuntimeError(
            f"{owed[0]} delivery wallet(s) still hold {owed[1]} paise between "
            "them. Couriers are being turned off, so that balance can never be "
            "spent down — it has to go back to the restaurants first. Refund "
            "them (app/wallet/service.py: refund), then re-run this migration."
        )

    # ⚠️ GUARD TWO: FOOD IN FLIGHT. A courier that has been booked is already
    # driving. Turning the dispatcher off underneath a live booking strands a
    # real order, and `DeliveryDispatcher` would no longer be watching it.
    # `IN` with an expanding bindparam rather than `= ANY(:live)`: the latter is
    # Postgres-only, and `tests/delivery/test_in_house_migration.py` replays
    # this revision on SQLite the way every other migration test here does.
    live = bind.execute(
        sa.text("SELECT count(*) FROM deliveries WHERE status IN :live").bindparams(
            sa.bindparam("live", value=list(LIVE_DELIVERY), expanding=True)
        )
    ).scalar_one()
    if live:
        raise RuntimeError(
            f"{live} delivery/deliveries are still live. Let them land (or "
            "cancel them in the console) before turning couriers off — this "
            "migration will not strand food that a rider is already carrying."
        )

    # A fee must exist before the switch can go on: `self_delivery_fee_paise`
    # NULL means "never configured", and both `app/api/admin.py` and
    # `app/api/courier.py` refuse the combination. `delivery_fee_paise` is the
    # right number to seed it with — it is what the restaurant already chose
    # and what its diners were already being charged, so nobody's bill moves on
    # the day this ships. Capped, because the API caps it.
    #
    # A CASE rather than `LEAST(...)`, which SQLite does not have — see the
    # bindparam note above. The cap matters: `delivery_fee_paise` was a
    # courier's advertised fee and is unbounded, while the rider fee is capped
    # at ₹30 everywhere else, and a migration is a poor place to invent the one
    # restaurant that charges more than the API would ever accept.
    op.execute(
        sa.text(
            "UPDATE restaurants SET self_delivery_fee_paise = CASE "
            "  WHEN coalesce(delivery_fee_paise, 0) > :cap THEN :cap "
            "  ELSE coalesce(delivery_fee_paise, 0) END "
            "WHERE self_delivery_fee_paise IS NULL"
        ).bindparams(cap=FEE_CAP_PAISE)
    )

    op.execute("UPDATE restaurants SET self_delivery = true WHERE self_delivery = false")

    # ⚠️ THE DEFAULT MOVES TOO, OR THE NEXT RESTAURANT ONBOARDS INTO THE GAP
    # THIS MIGRATION JUST CLOSED. `app/models/wallet.py:4` records the old
    # default as load-bearing ("`self_delivery = false` is the default"); it is
    # now the opposite, and a row created tomorrow must not need a second
    # migration to be deliverable.
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "self_delivery",
            existing_type=sa.Boolean(),
            server_default=sa.text("true"),
            existing_nullable=False,
        )

    # Credentials are LEFT IN PLACE and merely taken out of service. Same
    # reasoning as README §73 for Uber Direct: coming out of rotation is a
    # configuration change, not a reason to destroy an account somebody
    # attached and may want back. `enabled = false` is what the console shows
    # and what `registry.couriers_for` already filters on, so this makes the
    # database agree with the config rather than relying on it alone.
    op.execute("UPDATE courier_accounts SET enabled = false WHERE enabled = true")


def downgrade() -> None:
    # Deliberately partial, and it says so. Which restaurants were on couriers
    # and which were already in-house is not recoverable from this table once
    # the column is uniformly true — `audit_log` holds the history, not here.
    # Restoring the default is the part that matters: it stops NEW rows being
    # created in-house while someone is putting couriers back.
    with op.batch_alter_table("restaurants") as batch:
        batch.alter_column(
            "self_delivery",
            existing_type=sa.Boolean(),
            server_default=sa.text("false"),
            existing_nullable=False,
        )
