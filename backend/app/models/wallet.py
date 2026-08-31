"""The delivery wallet: what a restaurant has prepaid for courier delivery.

WHY THIS EXISTS. Until now a restaurant on courier delivery cost NOKVO money
before it paid any: `self_delivery = false` is the default,
`app/delivery/dispatcher.py` books a courier, and `deliveries.booked_fee_paise`
records a charge nobody funded. This is the other side of that number. Courier
delivery becomes prepaid — top up, and every booking is debited at the price
the courier actually charged.

⚠️ THE PRESENCE OF A `delivery_wallets` ROW IS THE ROLLOUT FLAG, AND THAT IS
LOAD-BEARING RATHER THAN INCIDENTAL. `self_delivery` defaults to false, so on
the day this ships every restaurant on the platform is nominally "courier
delivery" and not one of them has a wallet. A rule that read "no balance, no
dispatch" would switch off delivery for all of them at once. **No row means
this restaurant is not on the wallet model and dispatches exactly as it did
before.** Staff create the row when a restaurant is moved onto it. The same
reasoning §56 used for a nullable fee: absence is "never configured", which is
a different fact from zero.

THREE TABLES, AND EACH ANSWERS ONE QUESTION.

    delivery_wallets          what is this restaurant's balance right now
    delivery_wallet_entries   how did it get there
    wallet_topups             what did somebody start paying, and did it land

⚠️ NOT IN `app/models/delivery.py`. That module is about couriers — who a
restaurant can dispatch to and what happened when it did. A ledger that lives
next to `deliveries` acquires courier-shaped assumptions from whoever reads it
next, and this one has to survive the day money arrives from somewhere else.
The same separation §56 drew for the restaurant's own rider.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

#: The smallest top-up. Five hundred rupees.
#:
#: ONE DEFINITION, because this number appears in the Pydantic validator, in the
#: console's input and in the tests — the shape `SELF_DELIVERY_FEE_CAP_PAISE`
#: established. Three literals drift, and the one that drifts is a real charge
#: on a real restaurant.
MIN_TOPUP_PAISE = 50_000

#: When to start warning. Roughly two deliveries at the ~₹94 quotes README §52
#: measured live, which is enough notice to act on and not so much that the
#: warning becomes background noise.
LOW_BALANCE_PAISE = 15_000


def _now() -> datetime:
    return datetime.now(UTC)


class DeliveryWallet(Base):
    """One restaurant's prepaid balance for courier delivery."""

    __tablename__ = "delivery_wallets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )

    #: ⚠️ A CACHE OF THE LEDGER, NOT THE TRUTH. `delivery_wallet_entries` is the
    #: truth; this is `SUM(amount_paise)` kept alongside it.
    #:
    #: Both exist because the debit happens on the BOOKING path, and a SUM over
    #: a table that grows with every delivery is a cost that grows with it —
    #: the same argument `courier_stats` makes for counters over a scan at
    #: decision time. `tests/wallet/` asserts the two agree, so the cache
    #: cannot drift quietly.
    #:
    #: ⚠️ MAY GO NEGATIVE, by exactly one delivery's worth. See
    #: `app/wallet/service.py:debit` — the balance is checked against the
    #: QUOTED fee and debited the BOOKED one, and §51 says those differ.
    balance_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: Raised once when the balance first drops below `LOW_BALANCE_PAISE`, and
    #: cleared by any top-up. A timestamp rather than a flag for
    #: `orders.sla_warned_at`'s reason: "when were they warned" is the question
    #: asked after somebody complains that delivery stopped without notice.
    low_balance_warned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    entries: Mapped[list["WalletEntry"]] = relationship(
        back_populates="wallet",
        cascade="all, delete-orphan",
        order_by="WalletEntry.id",
    )

    def low(self) -> bool:
        return self.balance_paise < LOW_BALANCE_PAISE

    def covers(self, amount_paise: int) -> bool:
        """Whether this wallet can pay for something costing `amount_paise`.

        Strictly: a balance of exactly the quote is enough. A balance already
        below zero covers nothing, which is what stops one overdraft becoming
        two.
        """
        return self.balance_paise >= amount_paise


class WalletEntryKind(str, enum.Enum):
    """Why money moved.

    `refund` and `adjustment` are deliberately distinct. A refund reverses a
    specific delivery that was charged and should not have been; an adjustment
    is a human deciding something — goodwill, a correction, a migration. Both
    are staff actions and both are audited, but "we gave this back" and "we
    changed the number" are different sentences to read a year later.
    """

    topup = "topup"
    debit = "debit"
    refund = "refund"
    adjustment = "adjustment"


#: Kinds that must carry a positive amount, and kinds that must carry a
#: negative one. `adjustment` is in neither: it is the one kind allowed to go
#: either way, which is what makes it an adjustment.
CREDITS: tuple[WalletEntryKind, ...] = (
    WalletEntryKind.topup,
    WalletEntryKind.refund,
)
DEBITS: tuple[WalletEntryKind, ...] = (WalletEntryKind.debit,)


class WalletEntry(Base):
    """One movement. Append-only.

    A correction is a later entry, never an edit of an earlier one — which is
    the only property that makes a ledger worth having.
    """

    __tablename__ = "delivery_wallet_entries"
    __table_args__ = (
        # ⚠️ THIS IS WHAT MAKES A TOP-UP IDEMPOTENT. Razorpay retries a webhook
        # until it gets a fast 2xx, so a redelivered `payment.captured` is the
        # normal case rather than an attack, and crediting twice is real money.
        #
        # A PLAIN unique constraint rather than a partial index, on purpose:
        # both Postgres and SQLite treat NULLs as distinct in a unique index, so
        # the thousands of debits that carry no payment id do not collide with
        # each other. A partial index would buy nothing here and would be one
        # more dialect-specific construct to keep true.
        UniqueConstraint("payment_id", name="uq_wallet_entry_payment"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_wallets.id", ondelete="CASCADE"), index=True
    )
    #: Denormalised from the wallet so a tenant-scoped count does not have to
    #: join — `app/api/admin.py:_tally` filters every table by this one name.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    kind: Mapped[WalletEntryKind] = mapped_column(
        Enum(WalletEntryKind, name="wallet_entry_kind", native_enum=False),
        index=True,
    )

    #: ⚠️ SIGNED. Top-ups positive, debits negative, so the balance is
    #: `SUM(amount_paise)` — one expression, and no place for a sign convention
    #: to be applied twice or not at all. `CREDITS` and `DEBITS` above say which
    #: way each kind must point, and a test pins it, because `kind` and a signed
    #: amount are otherwise free to contradict each other.
    amount_paise: Mapped[int] = mapped_column(BigInteger)

    #: The balance immediately after this entry. Redundant with the running sum
    #: and worth it: "what was the balance when this delivery was booked" is
    #: answerable from one row instead of a replay, and a disagreement between
    #: this and the sum is how a bug in the debit path announces itself.
    balance_after_paise: Mapped[int] = mapped_column(BigInteger)

    #: What this debit paid for. SET NULL, not CASCADE: deleting a delivery must
    #: never delete the record that money moved for it — the same rule
    #: `order_items.menu_item_id` follows for a deleted dish.
    delivery_id: Mapped[int | None] = mapped_column(
        ForeignKey("deliveries.id", ondelete="SET NULL"), index=True
    )

    #: Razorpay's payment id, on a top-up. Null on everything else.
    payment_id: Mapped[str | None] = mapped_column(String(64))

    #: Why, in words, for the kinds a human caused. Read by nothing and written
    #: for whoever is asked about this row in six months.
    note: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )

    wallet: Mapped["DeliveryWallet"] = relationship(back_populates="entries")


class TopupStatus(str, enum.Enum):
    """Where one attempted payment got to.

    `pending` is written before the restaurant is sent to Razorpay's checkout,
    and most of the rows that stay there forever are somebody closing the tab. That is not a failure worth alerting on; it is
    the reason this table exists separately from the ledger, which only ever
    holds money that actually moved.
    """

    pending = "pending"
    paid = "paid"
    failed = "failed"


class WalletTopup(Base):
    """An intent to pay, created before the money exists."""

    __tablename__ = "wallet_topups"
    __table_args__ = (
        UniqueConstraint("razorpay_order_id", name="uq_topup_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: Razorpay's order id, minted by us through their API before the browser
    #: opens checkout. It is how a webhook — which knows nothing about our
    #: tenants — is attributed back to a restaurant.
    razorpay_order_id: Mapped[str] = mapped_column(String(64), index=True)

    amount_paise: Mapped[int] = mapped_column(BigInteger)

    status: Mapped[TopupStatus] = mapped_column(
        Enum(TopupStatus, name="topup_status", native_enum=False),
        default=TopupStatus.pending,
        index=True,
    )

    #: Set when a verified `payment.captured` arrives. The ledger entry carries
    #: the same value, and that is the join between an intent and the money.
    payment_id: Mapped[str | None] = mapped_column(String(64), index=True)

    #: Razorpay's own words when it refused. Kept verbatim for
    #: `login_codes.last_error`'s reason: the message is addressed to whoever
    #: has to fix it, and nothing we paraphrased would be more useful.
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
