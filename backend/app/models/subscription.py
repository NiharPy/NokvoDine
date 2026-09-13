"""What a restaurant is actually paying, and whether it is current.

One row per restaurant in `subscriptions`, holding the plan it chose, the term it
committed to, and the state of the mandate that collects the money. One row per
debit ATTEMPT in `subscription_charges`, which is the money ledger.

⚠️ `pending_mandate` NO LONGER SERVES, AND THIS REVERSES AN EARLIER DECISION.
This module used to argue the opposite at length: that a restaurant should trade
while its mandate was still unapproved, because UPI Autopay is confirmed on the
owner's phone — minutes later, possibly tomorrow, possibly never — and refusing
to finish onboarding until it landed would strand a kitchen whose owner was
standing right there. That argument was answered by a commercial decision: plan
choice and a successful payment are now a REQUIRED onboarding step, and nothing
serves before the money moves (README §124). The old ordering also let a
restaurant collect `priority` ranking and courier dispatch on a mandate it never
approved, which `has_priority` below had to special-case precisely because the
loophole was real.

The cost is stated rather than hidden: an owner who does not complete checkout
has a dark kitchen, and `BillingReconciler` chasing a stuck mandate is now on
the critical path rather than a tidy-up. `app/onboarding/reconciler.py` reaps the
rows that never get there.

⚠️ BUT `past_due` STILL DOES NOT SWITCH A KITCHEN OFF, AND THAT HALF STANDS.
A charge can fail for reasons that have nothing to do with willingness to pay —
a bank outage, a daily limit, a card reissued and the mandate lapsed with it. A
kitchen discovering mid-dinner that its bot has stopped answering diners is a
far worse outcome than a week of unpaid service, and it is the DINERS who would
notice first. Getting in is gated; being thrown out is a deliberate, later act.

So the two halves of §71.6 have come apart, and the distinction is worth
holding: *entry* is gated on payment, *continuation* is not.
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SubscriptionStatus(str, enum.Enum):
    """Where the money stands.

    `native_enum=False` for the same reason `UserRole` uses it: this rendered as
    VARCHAR is a column a new state can be added to without a migration, and
    that prediction has already paid off once.
    """

    #: Created, waiting for the owner to complete PayU checkout and — on UPI —
    #: approve the mandate in their own app.
    #: ⚠️ THE RESTAURANT DOES NOT TRADE IN THIS STATE. See the module docstring
    #: for the decision this reverses.
    pending_mandate = "pending_mandate"

    #: Mandate registered, charges landing.
    active = "active"

    #: A charge failed. Still serving; see the module docstring.
    past_due = "past_due"

    #: The owner cancelled, or the term ended without renewal.
    cancelled = "cancelled"

    #: The gateway gave up on the mandate after repeated failures.
    halted = "halted"


#: Statuses in which the platform keeps working normally.
#:
#: ⚠️ `pending_mandate` IS DELIBERATELY ABSENT — that is the hard gate, and it is
#: the one line of code that implements it. `past_due` is deliberately PRESENT:
#: see the module docstring on why entry and continuation are gated differently.
SERVING = (
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
)


class MandateInstrument(str, enum.Enum):
    """What the mandate is drawn on.

    ⚠️ LOAD-BEARING, NOT DECORATION. PayU's two-stage debit differs by
    instrument in ways that fail the charge if guessed: cards require an
    `invoiceDisplayNumber` on both the pre-debit notification and the debit,
    UPI requires a `mandateSeqNo` and asks merchants off NPCI's peak hours, and
    net banking needs no pre-debit notification at all. `app/billing/payu.py`
    branches on this and nothing else.
    """

    card = "card"
    upi = "upi"
    netbanking = "netbanking"


class Subscription(Base):
    """One restaurant's plan, term and mandate."""

    __tablename__ = "subscriptions"

    __table_args__ = (
        Index("ix_subscriptions_status", "status"),
        # Chasing pending mandates and past-due accounts are both "find the
        # stale ones" queries, and both run on a timer.
        Index("ix_subscriptions_status_checked", "status", "last_checked_at"),
        # The scheduling pass of `BillingReconciler` asks exactly this: which
        # active subscriptions are due a cycle.
        Index("ix_subscriptions_next_debit", "status", "next_debit_on"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: ⚠️ UNIQUE. A restaurant has ONE subscription; a second row would mean two
    #: mandates charging the same kitchen, and cancelling one would leave the
    #: other collecting. A plan change edits this row and records the change in
    #: `admin_audit_log`, rather than adding another.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), unique=True, index=True
    )

    #: The plan code from `app/models/plan.py`, which is the whole truth about
    #: what a plan is. Not a foreign key to anything: under PayU there is no
    #: remote plan object to join to — `si_details` carries the amount and the
    #: cycle inline on the mandate — so the closed table in code is all there is.
    plan_code: Mapped[str] = mapped_column(String(32))

    status: Mapped[SubscriptionStatus] = mapped_column(
        Enum(SubscriptionStatus, name="subscription_status", native_enum=False),
        default=SubscriptionStatus.pending_mandate,
        server_default=SubscriptionStatus.pending_mandate.value,
        nullable=False,
    )

    # ------------------------------------------------------------- the term
    #
    # ⚠️ WHAT WAS COMMITTED TO, NOT WHAT WAS PAID. The pricing sheet is explicit
    # that nothing is collected upfront, so these bound an obligation to keep
    # paying monthly — they are not a balance and nothing may treat them as one.
    term_months: Mapped[int] = mapped_column(Integer)
    term_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    term_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ------------------------------------------------------------- the gateway
    #
    # ⚠️ NAMED, NOT ASSUMED. These columns were `razorpay_*` until PayU replaced
    # it (README §124), and renaming a column across a live table is the kind of
    # migration nobody wants to run twice. A gateway that is a VALUE rather than
    # a column name makes the next switch a row change.
    gateway: Mapped[str] = mapped_column(
        String(16), default="payu", server_default="payu", nullable=False
    )

    #: PayU's `authpayuid` — which is the `mihpayid` of the CONSENT transaction,
    #: not a separate identifier they issue. Every later debit quotes it.
    #: Null until the owner completes checkout, which is a thing that happens in
    #: their browser and may simply never happen.
    mandate_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )

    #: OUR transaction id for the consent transaction. Kept because it is the
    #: only handle `verify_payment` accepts, and because the return POST and the
    #: webhook both identify themselves by it rather than by `mandate_id`.
    mandate_txnid: Mapped[str | None] = mapped_column(
        String(32), unique=True, index=True
    )

    mandate_instrument: Mapped[MandateInstrument | None] = mapped_column(
        Enum(MandateInstrument, name="mandate_instrument", native_enum=False)
    )

    mandate_registered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    #: UPI Autopay numbers each execution against the mandate, starting at 1 for
    #: the real-time consent debit. Ignored for cards and net banking.
    mandate_seq_no: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )

    #: ⚠️ THE SCHEDULE IS OURS NOW. Razorpay Subscriptions debited on its own
    #: timetable and told us afterwards; PayU's standing-instruction model does
    #: not debit at all unless we ask, twice, in the right order. This column is
    #: what `BillingReconciler` reads to know a cycle is owed. A date, not a
    #: timestamp: a billing day is a day, and storing an instant invites two
    #: replicas in different offsets to disagree about which day it is.
    next_debit_on: Mapped[date | None] = mapped_column(Date)

    # ----------------------------------------------------------- the money
    #
    # Set from a VERIFIED gateway response, never from a browser's say-so — the
    # same rule the wallet already follows. A client that says "payment
    # succeeded" is a client claiming something only PayU can attest to.
    last_charge_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_charge_paise: Mapped[int | None] = mapped_column(BigInteger)
    #: How many charges have actually landed. The honest answer to "have they
    #: paid?", and the thing a term is measured against.
    #:
    #: ⚠️ DERIVED FROM `subscription_charges`, AND A CACHE OF IT — exactly as
    #: `delivery_wallets.balance_paise` caches its ledger. The captured rows are
    #: the truth; this is the number a console reads without a join.
    charges_collected: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )

    #: When a charge last failed. Cleared on the next success, so its presence
    #: means "currently behind" rather than "was ever behind".
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Reconciler bookkeeping — when this row was last compared against PayU.
    #: Separate from `last_charge_at` because "we looked" and "money moved" are
    #: different facts and only one of them is the customer's.
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def serving(self) -> bool:
        """Whether the platform keeps working for this restaurant right now."""
        return self.status in SERVING

    @property
    def has_priority(self) -> bool:
        """Whether this subscription buys a promoted placement.

        Still both halves, and the second one is still the point: a plan whose
        mandate was never registered has not bought anything. The hard gate
        makes this less load-bearing than it was — a `pending_mandate`
        restaurant no longer appears in discovery at all — but "select the
        12-month plan, never pay" must not buy ranking even if some future
        surface stops checking `serving` first.
        """
        from app.models.plan import BY_CODE

        plan = BY_CODE.get(self.plan_code)
        return bool(plan and plan.priority) and self.status is SubscriptionStatus.active


class ChargeStatus(str, enum.Enum):
    """Where one attempted debit got to.

    `native_enum=False`, same reasoning as `SubscriptionStatus`: PayU's SI
    vocabulary is not finished with us yet.
    """

    #: A cycle is owed. Nothing has been sent to PayU.
    scheduled = "scheduled"

    #: `pre_debit_SI` accepted. ⚠️ THE DEBIT MAY NOT BE ATTEMPTED BEFORE THIS
    #: HAS BEEN TRUE FOR 48 HOURS — see `app/billing/reconciler.py`.
    notified = "notified"

    #: `si_transaction` sent, no verdict read back yet.
    submitted = "submitted"

    #: PayU says the money moved. ⚠️ TERMINAL AND UNIQUE PER CYCLE.
    captured = "captured"

    #: PayU is still deciding — UPI resolves in minutes, net banking at T+2.
    pending = "pending"

    #: PayU refused, or the attempt expired. A new attempt gets a NEW ROW.
    failed = "failed"


#: The statuses from which no further work is taken on a row.
CHARGE_TERMINAL = (ChargeStatus.captured, ChargeStatus.failed)

#: A charge that still occupies its cycle: everything except an outright
#: failure. ⚠️ `uq_charge_live` IS BUILT FROM THIS AND THE TWO MUST NOT DRIFT —
#: a status added to `ChargeStatus` without being classified here silently
#: widens what may be double-submitted. `tests/billing/test_charge_ledger.py`
#: asserts every member of `ChargeStatus` is either live or `failed`.
CHARGE_LIVE = (
    ChargeStatus.scheduled,
    ChargeStatus.notified,
    ChargeStatus.submitted,
    ChargeStatus.pending,
    ChargeStatus.captured,
)

#: Rendered into `uq_charge_live` for both dialects. Built from `CHARGE_LIVE`
#: rather than typed out, so the index and the tuple cannot disagree.
_LIVE_PREDICATE = "status IN (" + ", ".join(
    f"'{s.value}'" for s in CHARGE_LIVE
) + ")"


class SubscriptionCharge(Base):
    """One ATTEMPT at one billing cycle.

    ⚠️ ONE ROW PER ATTEMPT, NOT PER CYCLE, AND THAT IS THE WHOLE DESIGN. PayU
    refuses a reused `txnid`, so a retry cannot edit the row it is retrying — it
    needs a fresh id. Modelling a cycle as a single mutable row would therefore
    either lose the history of what was tried or reuse an id PayU will reject.
    So a cycle owns as many rows as it took, `attempt_no` orders them, and
    `uq_charge_captured` below is what makes "as many attempts as it took" safe.

    ⚠️ THE PARTIAL UNIQUE INDEX IS THE MONEY GUARD, NOT THE APPLICATION CODE.
    `uq_charge_live` permits at most one LIVE row per cycle — where live means
    anything not yet `failed`. So two reconciler ticks, a webhook redelivered a
    day later, and a return POST that raced its own webhook cannot between them
    charge a restaurant twice for September. This is the same lesson as
    `uq_wallet_entry_payment`: the application-level lookup handles the common
    redelivery, the constraint wins the race.

    ⚠️ AND THE PREDICATE COVERS EVERY LIVE STATUS, NOT JUST `captured`. This is
    the whole difference between a guard and a comfort. An index that permitted
    one captured row per cycle would let two attempts be SUBMITTED to PayU, and
    PayU would debit the restaurant twice; the second capture would then fail to
    record, so the database would look correct while the owner's statement
    showed ₹15,000. The row must be claimed BEFORE the money moves, which means
    `scheduled`, `notified`, `submitted` and `pending` have to collide too.

    A `failed` row frees the slot, which is what makes a retry legal — and is
    why this cannot be a plain `UNIQUE(subscription_id, cycle_index)`.
    """

    __tablename__ = "subscription_charges"

    __table_args__ = (
        # Our id at PayU, globally unique because that is what it is.
        UniqueConstraint("txnid", name="uq_charge_txnid"),
        # ⚠️ PayU's id for the money. The direct analogue of
        # `uq_wallet_entry_payment` — see the class docstring.
        UniqueConstraint("gateway_payment_id", name="uq_charge_payment"),
        # One attempt number per cycle, so two ticks racing to open attempt 2
        # end with one row and one loser.
        UniqueConstraint(
            "subscription_id", "cycle_index", "attempt_no", name="uq_charge_attempt"
        ),
        # ⚠️ AT MOST ONE LIVE CHARGE PER CYCLE. Partial, so the failed attempts
        # that preceded a success do not collide with each other — see the class
        # docstring for why the predicate must cover every pre-capture status
        # and not just `captured`.
        #
        # Both dialect predicates are declared because both dialects run this
        # table: Postgres in production, SQLite in the test suite. Declaring
        # only the Postgres one would make the constraint silently absent from
        # every test that claims to prove it — which is the failure mode that
        # makes a money guard worth nothing. Asserted against real Postgres in
        # `tests/billing/test_charge_constraints.py` as well.
        Index(
            "uq_charge_live",
            "subscription_id",
            "cycle_index",
            unique=True,
            postgresql_where=text(_LIVE_PREDICATE),
            sqlite_where=text(_LIVE_PREDICATE),
        ),
        # The reconciler's three passes are all "find rows in this status whose
        # date has come".
        Index("ix_charges_status_debit", "status", "debit_on"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    subscription_id: Mapped[int] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"), index=True
    )

    #: 1-based, and bounded by `Subscription.term_months`. Cycle 1 is collected
    #: by the consent transaction itself, so the first row the reconciler
    #: creates is normally cycle 2.
    cycle_index: Mapped[int] = mapped_column(Integer)

    #: 1-based. A second attempt at the same cycle after a failure.
    attempt_no: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )

    #: What this charge buys. Dates, not timestamps — see `next_debit_on`.
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)

    amount_paise: Mapped[int] = mapped_column(BigInteger)

    #: OUR id, sent to PayU as `txnid`, max 25 characters at their end.
    txnid: Mapped[str] = mapped_column(String(32))

    #: ⚠️ THE SAME VALUE MUST GO TO BOTH `pre_debit_SI` AND `si_transaction`,
    #: which is why it is stored rather than generated at each call site.
    #: Mandatory for card mandates; PayU ignores it for UPI.
    invoice_display_number: Mapped[str | None] = mapped_column(String(32))

    #: The pre-debit notification's own `requestId`.
    request_id: Mapped[str | None] = mapped_column(String(64))

    predebit_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    predebit_status: Mapped[str | None] = mapped_column(String(64))

    #: The day the money is meant to move.
    debit_on: Mapped[date] = mapped_column(Date, index=True)

    status: Mapped[ChargeStatus] = mapped_column(
        Enum(ChargeStatus, name="charge_status", native_enum=False),
        default=ChargeStatus.scheduled,
        server_default=ChargeStatus.scheduled.value,
        nullable=False,
    )

    #: PayU's `mihpayid` for this debit. Null until there is one, and unique
    #: when there is — see `uq_charge_payment`.
    gateway_payment_id: Mapped[str | None] = mapped_column(String(64))

    #: How many times we have asked PayU about this row. Not the same as
    #: `attempt_no`: one attempt may be re-queried several times while `pending`.
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    #: PayU's own words, kept verbatim for whoever has to fix it — the reason
    #: `wallet_topups.last_error` exists.
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def terminal(self) -> bool:
        return self.status in CHARGE_TERMINAL
