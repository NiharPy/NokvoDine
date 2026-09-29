"""Money going OUT to a restaurant, in batches a person releases.

⚠️ **THIS IS THE ONLY TABLE IN THE SYSTEM THAT SENDS MONEY TO SOMEBODY ELSE'S
BANK ACCOUNT.** `orders` collects, `refunds` give back to the person who paid,
and the delivery wallet spends against a courier. This pays a third party from
NOKVO's own balance, which is why the shape below is cautious in ways the rest
of the schema is not.

WHY A BATCH EXISTS AT ALL, RATHER THAN PAYING EACH ORDER

`app/orders/settlements.py` already answers "what is owed" from
`orders.split_at IS NULL`. A payout is not a second answer to that question —
it is a RECORD OF ONE ATTEMPT to discharge some of it, with the amount frozen at
the moment it was computed. The freeze is the point: a transfer that says
₹4,210 must keep meaning ₹4,210 even if an order is refunded an hour later, or
the money that left and the money we think left stop matching.

⚠️ **`split_at` IS STAMPED WHEN THE TRANSFER SUCCEEDS, NEVER WHEN IT IS QUEUED.**
A queued batch that fails must leave its orders owed — stamping early would mark
money as settled that no bank ever moved, and the debt would vanish from the one
report that shows it.

⚠️ **AND AN ORDER CANNOT SIT IN TWO LIVE BATCHES.** The partial unique index
below is the same idiom `uq_live_delivery_per_order` uses for the same reason: a
retry after a failure is a legitimate second row, but the same order queued
twice is paying for it twice. A FAILED batch releases its orders back to the
owed pool, which is what makes the retry safe.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def _now() -> datetime:
    return datetime.now(UTC)


class PayoutStatus(str, enum.Enum):
    """Where one batch got to.

    `queued` is built by a loop; every state after it is entered because a
    person released it or because the gateway answered.
    """

    #: Computed and waiting for a human. No money has moved and none is
    #: promised — the decision recorded with this project was that everything
    #: is automated EXCEPT the moment money leaves.
    queued = "queued"
    #: Handed to Cashfree. In flight, and no longer ours to cancel.
    released = "released"
    paid = "paid"
    #: The gateway refused, or the transfer failed after acceptance. The orders
    #: go back into the owed pool; see the partial index.
    failed = "failed"
    #: Voided before it was ever sent, because the orders it proposed were
    #: settled by hand instead.
    #:
    #: ⚠️ **NOT `failed`, AND THE DISTINCTION IS THE WHOLE POINT OF A SEPARATE
    #: STATUS.** `failed` means the gateway was asked and said no — it carries a
    #: `last_error` somebody has to act on, and `refunded_after_payout` and every
    #: operator reading the log treat it as an incident. This batch was never
    #: sent, nothing went wrong, and a person simply paid by bank transfer
    #: instead. Recording that as a failure would manufacture an incident per
    #: manual settlement, which on a deployment not using Payouts at all is
    #: every settlement there is.
    #:
    #: No migration: `payouts.status` is a plain `String(16)` with no CHECK
    #: constraint — SQLAlchemy 2.0's `Enum(native_enum=False)` does not create
    #: one — so a new value is a code change only.
    cancelled = "cancelled"


#: Batches holding a claim on their orders, as the partial unique index counts
#: it. `payout_items.live` is what the index can actually read; this is the set
#: of statuses that flag is true for.
#:
#: ⚠️ **THIS IS NOT THE SAME QUESTION AS "IS THE ORDER STILL OWED".** A `queued`
#: batch is a PROPOSAL — no money has moved and nobody has promised any — and
#: `settlements._owed` therefore keeps showing its orders. See `SENT_PAYOUT`.
LIVE_PAYOUT: tuple[PayoutStatus, ...] = (
    PayoutStatus.queued,
    PayoutStatus.released,
    PayoutStatus.paid,
)

#: Batches where money is in flight or already gone.
#:
#: ⚠️ **AN ORDER IN ONE OF THESE MUST NEVER LOOK SETTLEABLE AGAIN.** Showing it
#: would invite a second transfer for money that has already left — the one
#: mistake in this arrangement that cannot be undone by editing a row. `queued`
#: is deliberately absent; see `claim_is_binding` for the one queued case that
#: still counts.
SENT_PAYOUT: tuple[PayoutStatus, ...] = (
    PayoutStatus.released,
    PayoutStatus.paid,
)


class Payout(Base):
    __tablename__ = "payouts"
    __table_args__ = (
        # ⚠️ OUR id AT THE GATEWAY, UNIQUE, AND THAT CONSTRAINT IS THE
        # IDEMPOTENCY. Cashfree treats `transfer_id` as the key that stops a
        # retried request paying twice; two rows sharing one would make a
        # redelivered webhook resolve to whichever was found first — the same
        # reasoning `orders.payment_txnid` carries.
        UniqueConstraint("transfer_id", name="uq_payout_transfer_id"),
        Index("ix_payouts_status", "status", "id"),
        Index("ix_payouts_restaurant", "restaurant_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: ⚠️ **NULLABLE AND `SET NULL` SINCE README §182**, for `invoices`' reason:
    #: this is money that left NOKVO's bank for somebody else's, and
    #: `app/legal/restaurant-deletion/v1.md` §4.3 retains settlement records as
    #: "tax, accounting and payment-regulation law requires". `amount_paise` is
    #: already frozen at the moment it was computed, so an orphaned row is
    #: still a complete record of one transfer.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )

    status: Mapped[PayoutStatus] = mapped_column(
        Enum(PayoutStatus, name="payout_status", native_enum=False),
        default=PayoutStatus.queued,
    )

    #: FROZEN AT QUEUE TIME, and never recomputed. See the module docstring.
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    order_count: Mapped[int] = mapped_column(Integer, default=0)

    #: Our id at Cashfree. Assigned when the row is created so a release can be
    #: retried without inventing a second one.
    transfer_id: Mapped[str] = mapped_column(String(64))
    #: Who it was sent to, as Cashfree knows them. Recorded on the batch rather
    #: than read from the restaurant at settlement time: a beneficiary edited
    #: tomorrow must not rewrite where yesterday's money went — the same rule
    #: `orders.delivery_address_text` follows.
    beneficiary_id: Mapped[str | None] = mapped_column(String(64))
    #: Cashfree's own reference, for a bank statement and a support ticket.
    gateway_reference: Mapped[str | None] = mapped_column(String(120))
    #: Shown verbatim to whoever has to act on it, never paraphrased.
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["PayoutItem"]] = relationship(
        back_populates="payout", cascade="all, delete-orphan", lazy="selectin"
    )


class PayoutItem(Base):
    """One order inside one batch, with its share frozen beside it."""

    __tablename__ = "payout_items"
    __table_args__ = (
        # ⚠️ ONE LIVE BATCH PER ORDER — the property `uq_live_delivery_per_order`
        # gives `deliveries`, enforced by the database rather than by whoever
        # writes the next query.
        #
        # ⚠️ **AND IT CANNOT BE A PREDICATE OVER `payouts.status`, WHICH IS THE
        # OBVIOUS WAY TO WRITE IT.** Postgres forbids a SUBQUERY in an index
        # predicate, so `WHERE payout_id IN (SELECT … FROM payouts …)` is
        # rejected at CREATE INDEX — it would have passed review, passed SQLite,
        # and failed the production migration. Hence `live` on this row: a flag
        # the predicate can read without leaving the table.
        Index(
            "uq_live_payout_per_order",
            "order_id",
            unique=True,
            sqlite_where=text("live = 1"),
            postgresql_where=text("live"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payout_id: Mapped[int] = mapped_column(
        ForeignKey("payouts.id", ondelete="CASCADE"), index=True
    )
    #: ⚠️ **`SET NULL` SINCE README §182**, for `invoices.order_id`'s reason:
    #: `orders` cascades from `restaurants`, so CASCADE here would empty a
    #: surviving payout of every line the moment its restaurant was purged.
    #: `share_paise` is frozen when the batch is built, so a line naming no
    #: order is still a complete record of what was transferred for it.
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), index=True
    )
    #: What this order contributed, as computed when the batch was built.
    share_paise: Mapped[int] = mapped_column(BigInteger)

    #: Whether this row still claims its order. Cleared when the batch FAILS,
    #: which is what returns the order to `settlements.owed_*` and lets a retry
    #: pick it up.
    #:
    #: ⚠️ IT IS NOT A DUPLICATE OF `payouts.status`, IT IS WHAT THE INDEX CAN
    #: SEE. The status stays the single answer to "what happened to this
    #: batch"; this answers "is this order spoken for", which a unique index has
    #: to be able to evaluate on this row alone. Written in exactly one place —
    #: `payouts.service.mark_failed`.
    #:
    #: ⚠️ AND THE ROW SURVIVES. Deleting items on failure would enforce the same
    #: rule and lose the answer to "what was in the batch that failed", which is
    #: the first question anybody asks about one.
    live: Mapped[bool] = mapped_column(Boolean, default=True)

    payout: Mapped[Payout] = relationship(back_populates="items")


def claim_is_binding():
    """SQL predicate: this batch's hold on its orders may NOT be let go.

    One definition, because two surfaces ask it and a disagreement between them
    pays an order twice: `settlements._owed` uses it to decide what is still
    owed, and `settlements._cancel_queued_claims` uses it to decide what a hand
    transfer is allowed to void.

    Two cases, and the second is the subtle one:

    **Released or paid.** Money has moved or is moving. Obvious.

    ⚠️ **AND A QUEUED BATCH THAT CARRIES A `last_error`.** `release()` calls this
    out as *"the most dangerous case in this file"*: a `CashfreeError` with no
    status code means the call never landed, so a transfer MAY YET BE IN FLIGHT.
    The batch is deliberately left `queued` so the same `transfer_id` can be
    retried — and `last_error` is stamped and committed on the way past, which
    makes "somebody attempted this and we do not know what happened" a question
    the database can answer.

    Without this arm, un-hiding queued batches from the owed report would put
    those orders back on the Settler ledger where a person could settle them by
    hand while Cashfree completes the transfer anyway. A pure proposal — queued,
    never attempted, no error — is safe to show, and hiding it is what made the
    payable invisible on a deployment that never releases anything.
    """
    from sqlalchemy import and_, or_

    return or_(
        Payout.status.in_(SENT_PAYOUT),
        and_(
            Payout.status == PayoutStatus.queued,
            Payout.last_error.is_not(None),
        ),
    )
