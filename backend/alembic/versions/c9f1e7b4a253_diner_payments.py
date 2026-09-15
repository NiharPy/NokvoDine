"""A diner's money: paid before the kitchen sees it, split to the restaurant.

Revision ID: c9f1e7b4a253
Revises: b7a4e2c91f06
Create Date: 2026-09-15

HAND-WRITTEN, per README §56.

⚠️ **THIS IS THE MIGRATION WHERE MONEY STARTS FLOWING OUTWARD.** Until now every
financial column in this schema existed to collect — the subscription, the
campaign, the ₹7.50 service charge. `restaurants.bank_*` and `orders.refund_*`
are the first that point the other way.

README §73.1 recorded NOKVO custody of a restaurant's money as considered and
REJECTED, and §82 reaffirmed it. That decision was about the Pidge wallet.
Diner payments are decided the other way round, deliberately, and the section
added alongside this migration says why. Anyone reading §73.1 alone will
conclude these columns are a mistake; they are not, they are a later decision on
a different question.

⚠️ **`pending_payment` NEEDS NO SCHEMA CHANGE, AND THAT IS VERIFIED RATHER THAN
ASSUMED.** `d5b83f1c9a47` established against the live database that
`Enum(native_enum=False)` creates **no CHECK constraint** — SQLAlchemy 2.0
defaults `create_constraint=False` — so there is nothing to drop and rebuild and
no Postgres enum type to ALTER. The column is a plain VARCHAR sized from the
longest member, which is `out_for_delivery` at 16; `pending_payment` is 15 and
fits in what is already there.

The first draft of this migration rebuilt a CHECK constraint that does not
exist. It would have failed on `DROP CONSTRAINT order_status` against every
deployment.

WHAT IS ADDED, AND WHY EACH IS NOT DERIVABLE FROM SOMETHING THAT EXISTS

    orders.payment_txnid        our `dk…` id at the gateway. UNIQUE, because it
                                is the key the webhook routes on — two orders
                                sharing one would apply a payment to whichever
                                row was found first.
    orders.gateway_payment_id   Cashfree's id. UNIQUE, and that constraint IS
                                the idempotency: a redelivered webhook is the
                                ordinary case, and the database refusing the
                                second write is more reliable than any
                                check-then-insert this code could perform.
    orders.paid_at              when the money actually arrived.
    orders.split_at             when the restaurant's share was sent on.
                                ⚠️ NULL IS LOAD-BEARING. A Cashfree refund
                                BEFORE a split goes straight back to the diner's
                                own instrument; AFTER one it has to come out of
                                a settlement. This column tells them apart, and
                                it is why the split waits for the kitchen to
                                accept.
    orders.refund_id            ours, derived from the order code so a retried
                                rejection asks for the SAME refund.
    orders.refunded_at          when it was accepted.
    orders.refund_error         why it was not, VERBATIM. A failed refund is
                                money owed to a person and must not decay into
                                a log line nobody reads.

    restaurants.bank_account_number / bank_ifsc / bank_account_holder
                                where this kitchen's takings settle. Nothing
                                resembling this existed anywhere in the schema —
                                no column, no model, no migration.
    restaurants.cashfree_vendor_id
                                its Easy Split identity. ⚠️ PRESENT IS NOT
                                PAYABLE: a new vendor is `IN_BANK_VALIDATION`
                                until Cashfree's penny-drop clears, so checkout
                                reads the live status rather than this column.

⚠️ **NO BACKFILL.** Every existing order predates diner payments and is already
past the question by definition. Stamping `paid_at = created_at` would invent
payments that never happened and put fictional rows in front of anyone
reconciling against a Cashfree settlement. They stay NULL, which reads as "not
paid through this system" — true, and the only honest answer.
"""

from alembic import op
import sqlalchemy as sa

revision = "c9f1e7b4a253"
down_revision = "b7a4e2c91f06"
branch_labels = None
depends_on = None

_ORDER_COLUMNS = (
    ("payment_txnid", sa.String(40)),
    ("gateway_payment_id", sa.String(64)),
    ("paid_at", sa.DateTime(timezone=True)),
    ("split_at", sa.DateTime(timezone=True)),
    ("refund_id", sa.String(40)),
    ("refunded_at", sa.DateTime(timezone=True)),
    ("refund_error", sa.String(500)),
)

_RESTAURANT_COLUMNS = (
    ("bank_account_number", sa.String(18)),
    ("bank_ifsc", sa.String(11)),
    ("bank_account_holder", sa.String(120)),
    ("cashfree_vendor_id", sa.String(64)),
)


def upgrade() -> None:
    for name, type_ in _ORDER_COLUMNS:
        op.add_column("orders", sa.Column(name, type_, nullable=True))

    # ⚠️ NULL REPEATS FREELY UNDER A UNIQUE CONSTRAINT IN SQL, which is exactly
    # what is wanted: every unpaid order coexists, and no two paid ones can
    # claim the same money.
    op.create_unique_constraint("uq_order_payment_txnid", "orders", ["payment_txnid"])
    op.create_unique_constraint(
        "uq_order_gateway_payment", "orders", ["gateway_payment_id"]
    )

    for name, type_ in _RESTAURANT_COLUMNS:
        op.add_column("restaurants", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    """Drop what was added. Refuses rather than stranding an order.

    ⚠️ AN ORDER IN `pending_payment` HAS NOWHERE TO GO. The value stops being
    one the application knows, and quietly rewriting it to `new` would hand a
    kitchen an order nobody paid for — the single worst outcome this whole
    feature exists to prevent. Resolve them deliberately, then run this.
    """
    stranded = op.get_bind().execute(
        sa.text("SELECT count(*) FROM orders WHERE status = 'pending_payment'")
    ).scalar()
    if stranded:
        raise RuntimeError(
            f"{stranded} order(s) are in pending_payment. Downgrading would "
            "leave them in a state this application no longer understands, and "
            "a kitchen could be handed food nobody paid for. Resolve them "
            "first — refund and cancel, or mark them paid — then retry."
        )

    op.drop_constraint("uq_order_gateway_payment", "orders", type_="unique")
    op.drop_constraint("uq_order_payment_txnid", "orders", type_="unique")
    for name, _ in reversed(_ORDER_COLUMNS):
        op.drop_column("orders", name)
    for name, _ in reversed(_RESTAURANT_COLUMNS):
        op.drop_column("restaurants", name)
