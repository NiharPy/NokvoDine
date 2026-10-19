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

    #: Created, waiting for the owner to complete Cashfree checkout and — on UPI —
    #: approve the mandate in their own app.
    #: ⚠️ THE RESTAURANT DOES NOT TRADE IN THIS STATE. See the module docstring
    #: for the decision this reverses.
    pending_mandate = "pending_mandate"

    #: A plan's features, paid for by nobody, until `trial.TRIAL_ENDS_AT`.
    #:
    #: ⚠️ **THIS REVERSES §124's RULE FOR A WEEK, DELIBERATELY.** That rule is
    #: "nothing trades before the money has moved once", and `golive.paid()`
    #: still enforces it exactly as written — what changed is that
    #: `ready_to_open` now asks `entitled()`, which is `paid() OR trialling()`.
    #: A reader who widens `paid()` to include this state has undone the
    #: distinction rather than used it.
    #:
    #: ⚠️ AND IT IS ONCE PER RESTAURANT, FOREVER. `trial_started_at` is never
    #: cleared, so this status can be entered exactly once — see `start_trial`.
    trialing = "trialing"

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
    # ⚠️ A TRIAL SERVES, WHICH IS THE ENTIRE FEATURE. It is here rather than in
    # a special case at each reader for the reason `pending_mandate`'s absence
    # is: this tuple is the one place "is the platform working for them" is
    # answered, and a second answer elsewhere is how the two drift.
    SubscriptionStatus.trialing,
)


class MandateInstrument(str, enum.Enum):
    """What the mandate is drawn on.

    ⚠️ STILL LOAD-BEARING, FOR ONE REASON RATHER THAN THREE. PayU's two-stage
    debit differed by
    instrument in ways that fail the charge if guessed: cards require an
    `invoiceDisplayNumber` on both the pre-debit notification and the debit,
    UPI requires a `mandateSeqNo` and asks merchants off NPCI's peak hours, and
    net banking needed no pre-debit notification at all — all three gone with
    §131. What survives is NPCI's off-peak request, which applies to UPI alone
    and shapes the instant `app/billing/schedule.py:schedule_at`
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
        # ⚠️ PARTIAL, BECAUSE ALMOST EVERY ROW IS NULL HERE. Both passes of
        # `app/billing/cancellation.py` run every 15 minutes forever looking
        # for the handful of restaurants that are leaving; a plain index would
        # carry the whole table to find none of them.
        Index(
            "ix_subscriptions_cancel_effective",
            "cancel_effective_on",
            postgresql_where=text("cancel_effective_on IS NOT NULL"),
        ),
        Index(
            "ix_subscriptions_ended",
            "ended_at",
            postgresql_where=text("ended_at IS NOT NULL"),
        ),
        # ⚠️ UNIQUE, FOR `uq_charge_txnid`'S REASON. This is what a Cashfree
        # webhook is matched back to, and two rows sharing one would let a
        # single payment end the wrong restaurant's plan.
        UniqueConstraint("cancel_txnid", name="uq_subscription_cancel_txnid"),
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
    #: what a plan is. Not a foreign key to anything: there is no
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

    #: What this restaurant actually pays each month, in paise.
    #:
    #: ⚠️ **THE DEAL, NOT THE CATALOGUE — AND THE ROW THE GATEWAY IS TOLD
    #: ABOUT.** `Plan.monthly_paise` is the list price every plan quotes;
    #: this is what a rep agreed with an owner in the room, anywhere between
    #: `MIN_MONTHLY_PAISE` and `MONTHLY_PAISE`. Every amount that leaves this
    #: system reads THIS: the mandate registered at Cashfree, the first
    #: collection, and every recurring debit the reconciler raises.
    #:
    #: ⚠️ **AND IT IS FIXED ONCE THE MANDATE EXISTS.** A Cashfree subscription
    #: carries `plan_amount`, `plan_max_amount` and `authorization_amount`, all
    #: registered at authorisation — so changing this afterwards changes what
    #: this system believes while the bank goes on debiting the old figure.
    #: That is why the number is collected during onboarding, before the owner
    #: is handed the payment step, and not from a console field later.
    #:
    #: NOT NULL with the old fixed price as its server default: every
    #: subscription written before this existed was ₹7,500, so recording that
    #: is a fact rather than an assumption.
    monthly_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("750000")
    )
    term_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    term_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --------------------------------------------------------- the free trial
    #
    # ⚠️ **`trial_started_at` IS THE ONCE-ONLY MARKER AND IS NEVER CLEARED.** Not
    # on expiry, not on conversion, not on cancellation. Its presence is the
    # whole enforcement of "a restaurant may do this once", so anything that
    # resets it hands out a second trial — and `restaurant_id` is UNIQUE on this
    # table, so this row IS the restaurant's record.
    #
    # ⚠️ IT LEAKS IN EXACTLY ONE WAY, AND THAT IS KNOWN RATHER THAN OVERLOOKED:
    # `payouts`-style cascade means deleting a restaurant deletes this row, so
    # delete-and-recreate earns a fresh trial. Closing that needs a key that
    # outlives the restaurant — owner phone or GST in a table with no FK, the
    # trick `admin_audit_log` uses — and is deliberately NOT built until reps
    # are known to hold delete rights.
    trial_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: ⚠️ COPIED FROM `trial.TRIAL_ENDS_AT` AT START AND NEVER RE-READ. A window that
    #: is derived on every read moves when the constant does, and a restaurant
    #: mid-trial would silently gain or lose days because somebody edited a
    #: number. The same reason `payouts.amount_paise` is frozen.
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ------------------------------------------------------------- the gateway
    #
    # ⚠️ NAMED, NOT ASSUMED. These columns were `razorpay_*` until PayU replaced
    # it (README §124), and renaming a column across a live table is the kind of
    # migration nobody wants to run twice. A gateway that is a VALUE rather than
    # a column name makes the next switch a row change.
    gateway: Mapped[str] = mapped_column(
        String(16), default="cashfree", server_default="cashfree", nullable=False
    )

    #: Cashfree's `cf_subscription_id` — THEIR handle for the mandate, issued
    #: when it is created and quoted by every payment on it.
    #:
    #: Null until the owner completes authorization, which is a thing that
    #: happens in their browser and may simply never happen. It held PayU's
    #: `authpayuid` before §131 and means the same thing: the provider's name
    #: for a mandate, as opposed to ours directly below.
    mandate_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )

    #: OUR id for the mandate — and under Cashfree it is literally the
    #: `subscription_id` we send, not a separate transaction reference.
    #:
    #: ⚠️ THE `nk…` PREFIX ON IT IS LOAD-BEARING. `billing/service.py` routes an
    #: incoming webhook by it to tell a subscription from a marketing campaign
    #: (`mk…`), and §130 records why that matters: the subscription path is the
    #: one that registers a mandate.
    mandate_txnid: Mapped[str | None] = mapped_column(
        String(32), unique=True, index=True
    )

    mandate_instrument: Mapped[MandateInstrument | None] = mapped_column(
        Enum(MandateInstrument, name="mandate_instrument", native_enum=False)
    )

    mandate_registered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    #: ⚠️ THE SCHEDULE IS OURS. Razorpay Subscriptions debited on its own
    #: timetable and told us afterwards; PayU needed two calls in the right
    #: order; Cashfree needs one, on a date we choose. All three leave this
    #: column doing the same job — it is what `BillingReconciler` reads to know
    #: a cycle is owed, and it has outlived two gateways because a billing day
    #: was never the provider's idea. A date, not a
    #: timestamp: a billing day is a day, and storing an instant invites two
    #: replicas in different offsets to disagree about which day it is.
    next_debit_on: Mapped[date | None] = mapped_column(Date)

    # ----------------------------------------------------------- the money
    #
    # Set from a VERIFIED gateway response, never from a browser's say-so — the
    # same rule the wallet already follows. A client that says "payment
    # succeeded" is a client claiming something only the gateway can attest to.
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

    #: Reconciler bookkeeping — when this row was last compared against the gateway.
    #: Separate from `last_charge_at` because "we looked" and "money moved" are
    #: different facts and only one of them is the customer's.
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ----------------------------------------------------- leaving (README §182)
    #
    # ⚠️ **THE OWNER'S DECISION IS RECORDED HERE, AND `status` IS NOT TOUCHED
    # UNTIL THE TERM ACTUALLY ENDS.** That separation is the whole design, and
    # it is not tidiness: `Subscription.has_priority` below requires `status is
    # active`, so flipping to `cancelled` the moment somebody presses the button
    # would strip discovery priority they have paid for and are still being
    # served under. They bought the term; they keep it.
    #
    # `app/billing/cancellation.py` is the only writer of all four.

    #: When the owner pressed it. NULL means no cancellation is pending.
    #:
    #: ⚠️ SET WHEN THE BALANCE IS PAID, NOT WHEN THE BUTTON IS PRESSED. Terms
    #: §12.2 makes the remainder of the term payable on leaving, and a
    #: cancellation recorded before that payment lands is a restaurant that has
    #: left without settling. The press opens a checkout; the webhook writes
    #: this.
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    #: The date service stops — always this term's end, never sooner.
    #:
    #: ⚠️ A COPY OF `term_ends_at`, NOT A READ THROUGH TO IT, for
    #: `trial_ends_at`'s reason directly above: a date derived on every read
    #: moves when the thing it derives from is edited, and a restaurant that
    #: was told a date must keep it. It also survives a plan change.
    #:
    #: ⚠️ Terms §12.1 asks for 30 days' notice before the term ends or it
    #: renews. README §182 WAIVES that for self-serve cancellation — a button
    #: that silently commits somebody to another six months because they
    #: pressed it 29 days early is a dark pattern, not a notice period. So this
    #: is this term's end whenever it is pressed.
    cancel_effective_on: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    #: When the term actually ended and the kitchen was shut. **The purge clock
    #: starts here**, not at `cancel_requested_at` — Terms §12.3 grants the
    #: 30-day export window from termination, and a 6-month plan cancelled in
    #: month one is served for five more months before this is stamped.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Our id for the balance payment. `xk<id>-<yymm>-<8 hex>`.
    #:
    #: ⚠️ **THE `xk` PREFIX IS LOAD-BEARING**, exactly as `nk`, `mk` and `dk`
    #: are. `billing/service.apply_response` routes an incoming Cashfree webhook
    #: by prefix, and this is now a FOURTH product on that one endpoint. Without
    #: it a cancellation payment would have to be told from a mandate by
    #: querying both and hoping one matched — and getting that wrong in the
    #: other direction registers a standing instruction.
    #:
    #: ⚠️ AND IT IS A SEPARATE COLUMN FROM `mandate_txnid`, NOT A REUSE. That
    #: one identifies the consent transaction that CREATED the mandate; this
    #: identifies the one-off that ENDS it. A single column would make the
    #: webhook's answer to "what is this payment for" depend on when it arrived.
    cancel_txnid: Mapped[str | None] = mapped_column(String(32))

    #: Why they left, if they said. Free text, and deliberately so.
    #:
    #: ⚠️ `String(200)`, NOT AN ENUM, AND THAT IS A DECISION RATHER THAN A
    #: DEFAULT. `orders.cancellation_reason` is the same shape for the same
    #: reason, and typing it as an enum took the order board down in production
    #: — three of its four writers are machine-generated sentences, not enum
    #: members. This column has the same mix ahead of it (an owner's typed
    #: reason, and whatever a future automatic path writes), so it is settled
    #: here rather than inherited by analogy later.
    cancellation_reason: Mapped[str | None] = mapped_column(String(200))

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
    def trialling(self) -> bool:
        """Inside an unexpired free trial, right now.

        ⚠️ BOTH HALVES. The status alone would keep returning True after the
        window closed if a sweep were late or had never run, and the date alone
        would be true of a restaurant that converted and is now paying. The
        sweep is what CLOSES a kitchen; this is what decides entitlement, and it
        must not depend on the sweep having got there first.
        """
        if self.status is not SubscriptionStatus.trialing:
            return False
        if self.trial_ends_at is None:
            return False
        ends = self.trial_ends_at
        if ends.tzinfo is None:
            # SQLite reads `DateTime(timezone=True)` back naive; Postgres does
            # not. The same coercion `CourierAccount.circuit_open` makes.
            ends = ends.replace(tzinfo=UTC)
        return ends > datetime.now(UTC)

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

    `native_enum=False`, same reasoning as `SubscriptionStatus`: a gateway's
    vocabulary is not finished with us yet — §131 proved that by changing it.
    """

    #: A cycle is owed. Nothing has been sent to the gateway.
    scheduled = "scheduled"

    #: `pre_debit_SI` accepted. ⚠️ THE DEBIT MAY NOT BE ATTEMPTED BEFORE THIS
    #: HAS BEEN TRUE FOR 48 HOURS — see `app/billing/reconciler.py`.
    notified = "notified"

    #: `si_transaction` sent, no verdict read back yet.
    submitted = "submitted"

    #: The gateway says the money moved. ⚠️ TERMINAL AND UNIQUE PER CYCLE.
    captured = "captured"

    #: Still being decided — UPI resolves in minutes, net banking at T+2.
    pending = "pending"

    #: The gateway refused, or the attempt expired. A new attempt gets a NEW ROW.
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
    either lose the history of what was tried or reuse an id the gateway rejects.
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
    one captured row per cycle would let two attempts be SUBMITTED, and the
    gateway would debit the restaurant twice; the second capture would then fail to
    record, so the database would look correct while the owner's statement
    showed ₹15,000. The row must be claimed BEFORE the money moves, which means
    `scheduled`, `notified`, `submitted` and `pending` have to collide too.

    A `failed` row frees the slot, which is what makes a retry legal — and is
    why this cannot be a plain `UNIQUE(subscription_id, cycle_index)`.
    """

    __tablename__ = "subscription_charges"

    __table_args__ = (
        # Our id at the gateway, globally unique because that is what it is.
        UniqueConstraint("txnid", name="uq_charge_txnid"),
        # ⚠️ The gateway's id for the money. The direct analogue of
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

    #: OUR id for this attempt — sent to Cashfree as `payment_id`.
    #:
    #: ⚠️ CASHFREE IDENTIFIES A DEBIT BY `(subscription_id, payment_id)`, NOT BY
    #: THIS ALONE, which is a difference from PayU worth knowing: a bare id is
    #: no longer enough to ask "what happened to that charge". It is still ours,
    #: still one per attempt, and still what makes a retried reconciler tick
    #: reuse an attempt rather than raise a second debit against the mandate.
    #: The column keeps its name because renaming it would be a migration on
    #: money data to gain a synonym.
    txnid: Mapped[str] = mapped_column(String(32))

    #: The day the money is meant to move.
    debit_on: Mapped[date] = mapped_column(Date, index=True)

    status: Mapped[ChargeStatus] = mapped_column(
        Enum(ChargeStatus, name="charge_status", native_enum=False),
        default=ChargeStatus.scheduled,
        server_default=ChargeStatus.scheduled.value,
        nullable=False,
    )

    #: Cashfree's `cf_payment_id` for this debit. Null until there is one, and unique
    #: when there is — see `uq_charge_payment`.
    #: Cashfree's `cf_payment_id`. Theirs, not ours — the other half of the
    #: pair above.
    gateway_payment_id: Mapped[str | None] = mapped_column(String(64))

    # PayU recurring-debit bookkeeping. Cashfree legacy rows leave these NULL.
    predebit_status: Mapped[str | None] = mapped_column(String(64))
    predebit_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(String(64))
    invoice_display_number: Mapped[str | None] = mapped_column(String(32))

    #: How many times we have asked the gateway about this row. Not the same as
    #: `attempt_no`: one attempt may be re-queried several times while `pending`.
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    #: The gateway's own words, kept verbatim for whoever has to fix it — the reason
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
