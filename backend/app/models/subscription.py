"""What a restaurant is actually paying, and whether it is current.

One row per restaurant, holding the plan it chose, the term it committed to, and
the state of the mandate that collects the money.

⚠️ `pending_mandate` IS A NORMAL STATE, NOT AN ERROR, AND A RESTAURANT TRADES IN
IT. UPI Autopay asks the owner to approve the mandate in their own UPI app —
minutes later, on their own phone, possibly not until tomorrow, possibly never.
Refusing to finish onboarding until it lands would strand a restaurant whose
owner is standing right there with a working kitchen and a linked WhatsApp
number. So go-live does not wait, and `BillingReconciler` chases it afterwards,
exactly as `OnboardingReconciler` already chases WABA activation (§68).

⚠️ AND `past_due` DOES NOT SWITCH A KITCHEN OFF. A charge can fail for reasons
that have nothing to do with willingness to pay — a bank outage, a daily limit,
a lapsed mandate. A kitchen discovering mid-dinner that its bot has stopped
answering diners is a far worse outcome than a week of unpaid service, and it is
the diners who would notice first. Downgrade is a deliberate, later act.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SubscriptionStatus(str, enum.Enum):
    """Where the money stands.

    `native_enum=False` for the same reason `UserRole` uses it: this rendered as
    VARCHAR is a column a new state can be added to without a migration, and
    that prediction has already paid off once.
    """

    #: Created, waiting for the owner to approve the mandate in their UPI app.
    #: ⚠️ THE RESTAURANT IS LIVE AND TAKING ORDERS IN THIS STATE.
    pending_mandate = "pending_mandate"

    #: Mandate approved, charges landing.
    active = "active"

    #: A charge failed. Still serving; see the module docstring.
    past_due = "past_due"

    #: The owner cancelled, or the term ended without renewal.
    cancelled = "cancelled"

    #: Razorpay gave up on the mandate after repeated failures.
    halted = "halted"


#: Statuses in which the platform keeps working normally. Deliberately generous:
#: everything except an explicit end.
SERVING = (
    SubscriptionStatus.pending_mandate,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
)


class Subscription(Base):
    """One restaurant's plan, term and mandate."""

    __tablename__ = "subscriptions"

    __table_args__ = (
        Index("ix_subscriptions_status", "status"),
        # Chasing pending mandates and past-due accounts are both "find the
        # stale ones" queries, and both run on a timer.
        Index("ix_subscriptions_status_checked", "status", "last_checked_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: ⚠️ UNIQUE. A restaurant has ONE subscription; a second row would mean two
    #: mandates charging the same kitchen, and cancelling one would leave the
    #: other collecting. A plan change edits this row and records the change in
    #: `admin_audit_log`, rather than adding another.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), unique=True, index=True
    )

    #: The plan code from `app/models/plan.py`. Not a foreign key to `plans`:
    #: that table carries per-environment Razorpay ids and may legitimately be
    #: empty, and a subscription must not be unwritable because billing has not
    #: been wired up yet.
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

    # ------------------------------------------------------------- Razorpay
    #
    # Null until the subscription is created there, which is a network call and
    # therefore something that can fail after the restaurant already exists.
    razorpay_subscription_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )
    #: Where to send the owner to approve the mandate. Short-lived at Razorpay's
    #: end, so it is re-fetched rather than relied on days later.
    razorpay_short_url: Mapped[str | None] = mapped_column(String(500))

    # ----------------------------------------------------------- the money
    #
    # Set by the WEBHOOK, never by a browser redirect — the same rule the wallet
    # already follows. A client that says "payment succeeded" is a client
    # claiming something only Razorpay can attest to.
    last_charge_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_charge_paise: Mapped[int | None] = mapped_column(BigInteger)
    #: How many charges have actually landed. The honest answer to "have they
    #: paid?", and the thing a term is measured against.
    charges_collected: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )

    #: When a charge last failed. Cleared on the next success, so its presence
    #: means "currently behind" rather than "was ever behind".
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Reconciler bookkeeping — when this row was last compared against
    #: Razorpay. Separate from `last_charge_at` because "we looked" and "money
    #: moved" are different facts and only one of them is the customer's.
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

        ⚠️ BOTH HALVES MATTER, AND THE SECOND ONE IS THE POINT. A 12-month plan
        whose mandate was never approved has not bought anything yet, so a
        subscription that is not `active` gets no promotion no matter what plan
        it names. Otherwise "select the plan, never approve the mandate" would
        be a way to buy ranking for free.
        """
        from app.models.plan import BY_CODE

        plan = BY_CODE.get(self.plan_code)
        return bool(plan and plan.priority) and self.status is SubscriptionStatus.active
