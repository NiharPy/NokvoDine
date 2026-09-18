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

⚠️ **EDITED AFTER IT FAILED IN PRODUCTION, AND THAT IS ONLY ALLOWED BECAUSE IT
HAS NEVER SUCCEEDED ANYWHERE.** A migration is a historical record and is
normally immutable — but this one blocked its own deploy on 2026-09-17 and again
on 2026-09-18, so no database has ever run it, and there is no history to
preserve. What it refused on was one `pending` row: a dispatch that no courier
had accepted, on a platform that has never had a single `courier_accounts` row.
The guard was asking `LIVE`'s question rather than its own. See README §147.

⚠️ **AND THEN AGAIN, ONE STATE FURTHER ALONG.** With `pending` handled, the
next deploy stopped on a `booked` row — for an order that had already finished.
A dispatch row is only evidence of a rider while its ORDER is still live: no
callback ever closes a delivery whose courier account has gone, so `booked` is
where such rows stay forever. The guard reads the order too.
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

#: Delivery states where a courier has ACCEPTED the job: a rider is on the way
#: to the kitchen, or already carrying the food. `app/models/delivery.py`.
ACCEPTED = ("booked", "assigned", "picked_up")

#: Order states that mean the food still matters to somebody: placed, not
#: finished, not cancelled. `app/models/order.py:IN_FLIGHT`, spelled out here
#: rather than imported, for the reason `FEE_CAP_PAISE` above is.
#:
#: ⚠️ THE SECOND HALF OF "IS A RIDER CARRYING SOMEBODY'S DINNER?", AND THE
#: DISPATCH ROW CANNOT ANSWER IT ALONE. A delivery is `booked` until a callback
#: moves it, and no callback ever arrives once its courier account is gone — so
#: a row can sit in `booked` long after the order it belongs to was delivered or
#: cancelled. Refusing on one of those protects nobody: there is no rider, and
#: there has been no food for weeks.
ORDER_IN_FLIGHT = ("new", "preparing", "ready", "out_for_delivery")

#: A dispatch row that exists and that NOBODY HAS TAKEN. `pending` is written in
#: the same transaction as the order's status change, before any courier is
#: asked; `quoted` means a price came back and nothing was booked on it.
#:
#: ⚠️ THE GUARD BELOW USED TO REFUSE ON THESE TOO, AND IT WAS WRONG — it took
#: `app/models/delivery.py:LIVE` wholesale. That tuple answers the dispatcher's
#: question ("is this order still being delivered?"), where `pending` counts.
#: This migration asks a different one, in its own words: "is a rider already
#: carrying somebody's dinner?" — and for `pending` and `quoted` the answer is
#: no. Nothing has been accepted, no rider exists, and the food is still in the
#: kitchen.
#:
#: It cost a production deploy. One `pending` row — on a platform with no
#: `courier_accounts` row at all, so a row that could never have been dispatched
#: — blocked the cutover with a message about stranding food that nobody was
#: holding. See README §147.
UNCLAIMED = ("pending", "quoted")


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

    # ⚠️ GUARD TWO: FOOD IN FLIGHT — MEANING A COURIER HAS ACCEPTED IT. A booked
    # delivery is a rider already driving. Turning the dispatcher off underneath
    # one strands a real order, and `DeliveryDispatcher` would no longer be
    # watching it.
    #
    # `IN` with an expanding bindparam rather than `= ANY(:live)`: the latter is
    # Postgres-only, and `tests/delivery/test_in_house_migration.py` replays
    # this revision on SQLite the way every other migration test here does.
    #
    # ⚠️ AND IT NAMES THE ROWS RATHER THAN COUNTING THEM. The first version said
    # "1 delivery/deliveries are still live" and stopped — which is a refusal
    # nobody can act on from a deploy log: not which order, not which courier,
    # not whether anyone was actually carrying anything. A guard that blocks a
    # release owes the person reading it the row.
    accepted = bind.execute(
        sa.text(
            "SELECT d.id, d.order_id, d.status, d.external_id, o.status, o.code "
            "FROM deliveries d LEFT JOIN orders o ON o.id = d.order_id "
            "WHERE d.status IN :live ORDER BY d.id"
        ).bindparams(sa.bindparam("live", value=list(ACCEPTED), expanding=True))
    ).all()

    def _describe(row) -> str:
        return (
            f"delivery #{row[0]} (order {row[5] or row[1]}, dispatch {row[2]}, "
            f"order {row[4] or 'missing'}"
            + (f", courier ref {row[3]}" if row[3] else "")
            + ")"
        )

    # ⚠️ THE ORDER DECIDES, NOT THE DISPATCH ROW. A `booked` delivery whose order
    # was completed or cancelled is a row that never got its closing callback —
    # which is guaranteed once the courier account it belonged to is gone. There
    # is no rider and no food; refusing on it blocks the cutover on behalf of
    # nobody, which is precisely the failure README §147 is about, one state
    # further along.
    blocking = [row for row in accepted if row[4] in ORDER_IN_FLIGHT]
    stale = [row for row in accepted if row not in blocking]

    if blocking:
        rows = "; ".join(_describe(row) for row in blocking)
        raise RuntimeError(
            f"{len(blocking)} delivery/deliveries have been accepted by a "
            f"courier for an order that is still live: {rows}. Let them land, "
            "or cancel them in the console, before turning couriers off — this "
            "migration will not strand food that a rider is already carrying."
        )

    if stale:
        # ⚠️ PRINTED AND LEFT EXACTLY AS THEY ARE. Their orders are over, so
        # nothing reads them and nothing retries them — and "booked" may well be
        # the truth about a delivery that happened and was never called back.
        # Rewriting history to tidy a status would be inventing an outcome;
        # saying so in the deploy log costs nothing and hides nothing.
        print(
            f"{len(stale)} accepted delivery/deliveries belong to orders that "
            "are already finished, so nothing is in flight. Left untouched: "
            + "; ".join(_describe(row) for row in stale)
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

    # ⚠️ RESOLVED, NOT REFUSED, AND NOT LEFT ALONE EITHER. A `pending` or
    # `quoted` row is a dispatch nobody took, and after this migration nobody
    # ever will — there is no courier left to take it. Left as-is it would sit
    # in `deliveries` forever reading as live: `uq_live_delivery_per_order`
    # (partial, on exactly these states) would refuse a second attempt on that
    # order, and every "is this order still being delivered?" query would answer
    # yes about a row with no rider behind it.
    #
    # `failed` is the honest terminal state — "THIS COURIER refused or broke —
    # the order is untouched", which is precisely what happened: the courier
    # went away. The order itself is unharmed and the kitchen carries it, which
    # is what §145 is for.
    op.execute(
        sa.text(
            "UPDATE deliveries SET status = 'failed', last_error = :why, "
            "updated_at = CURRENT_TIMESTAMP WHERE status IN :unclaimed"
        ).bindparams(
            sa.bindparam("unclaimed", value=list(UNCLAIMED), expanding=True),
            why=(
                "Couriers were taken out of rotation (README §145) before this "
                "dispatch was accepted by one. Nothing was booked and nobody "
                "was carrying the order; the restaurant's own rider delivers it."
            ),
        )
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
