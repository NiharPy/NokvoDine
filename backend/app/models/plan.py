"""What a restaurant buys, and what it committed to.

Five plans, all ₹7,500 a month. They differ in TERM LENGTH and in what that term
unlocks — never in the monthly price, which the pricing sheet states twice:
*"The subscription remains ₹7,500/month regardless of contract length"* and
*"payment is made monthly on the 1st. No full upfront payment required."*

⚠️ SO A LONGER TERM IS A COMMITMENT, NOT A PREPAYMENT, and the two must not be
confused anywhere downstream. A 12-month plan does not mean ₹90,000 was
collected; it means twelve monthly charges were agreed to. `contract_paise` is
carried here for the one thing it is good for — showing the owner the number
they are agreeing to — and is never a receivable, never a balance, and never
charged.

⚠️ THE DEFINITIONS ARE A CLOSED TABLE, THE RAZORPAY ID IS NOT. Same discipline
as the taste vocabulary and the meal windows: what a plan IS lives here, in code
somebody can read and argue with. What a plan is CALLED AT RAZORPAY is
environment state and lives in the database — see `PlanRow` below, and the
warning on it, which is the whole reason these are two different things.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import BigInteger, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

#: Every plan, every term. The monthly price does not vary and is not a field
#: per plan for that reason — a column that is the same on every row invites
#: somebody to make it differ.
MONTHLY_PAISE = 750_000


@dataclass(frozen=True)
class Plan:
    """One row of the pricing sheet."""

    code: str
    months: int
    label: str
    #: What the sheet calls the "main unlock", shown as the card's headline.
    unlock: str
    #: The bullets, verbatim from the sheet. Shown to the owner before they
    #: agree, and quoted in the terms they accept.
    perks: tuple[str, ...]
    #: ⚠️ TRUE ONLY WHERE THE SHEET PROMISES "Priority Recommendation" — the 9
    #: and 12 month plans. `app/discovery/market.py` reads this and nothing
    #: else to decide a promoted placement, so widening it silently widens paid
    #: ranking. See §64's fairness rules, which constrain what it may do.
    priority: bool = False

    @property
    def monthly_paise(self) -> int:
        return MONTHLY_PAISE

    @property
    def contract_paise(self) -> int:
        """The full value of the term. ⚠️ NOT A RECEIVABLE — see the module
        docstring. Displayed to the owner, never charged and never owed."""
        return MONTHLY_PAISE * self.months


PLANS: tuple[Plan, ...] = (
    Plan(
        code="basic_1",
        months=1,
        label="1 Month",
        unlock="Basic",
        perks=("Nokvo Dine access",),
    ),
    Plan(
        code="marketing_3",
        months=3,
        label="3 Months",
        unlock="Marketing",
        perks=(
            "Restaurant marketed at least once per week",
            "Marketing through the Nokvo Dine WhatsApp network",
            "Customer activity/performance analytics",
        ),
    ),
    Plan(
        code="reminders_6",
        months=6,
        label="6 Months",
        unlock="Marketing + Reminders",
        perks=(
            "Restaurant marketed at least twice per week",
            "Order reminders at least twice per week to eligible registered/"
            "previous customers",
            "Customer activity/performance analytics",
        ),
    ),
    Plan(
        code="visibility_9",
        months=9,
        label="9 Months",
        unlock="Visibility + Priority",
        perks=(
            "Top placement/listing on Nokvo Dine website",
            "Featured on Nokvo's Instagram",
            "Priority Recommendation when Nokvo Dine recommends relevant "
            "restaurants to customers",
            "Twice-weekly marketing and reminders",
            "Customer activity/performance analytics",
        ),
        priority=True,
    ),
    Plan(
        code="growth_12",
        months=12,
        label="12 Months",
        unlock="Full Growth Package",
        perks=(
            "At least 2x weekly marketing",
            "At least 2x weekly order reminders",
            "Customer activity/performance analytics",
            "Top website placement",
            "Instagram feature",
            "Priority Recommendation",
            "3 professionally shot reels per year",
            "Reels published on Nokvo's social platforms",
            "Restaurant receives the final video files",
            "Video/reel content featured on Nokvo website",
            "Professional menu photo catalogue 3x per year",
        ),
        priority=True,
    ),
)

BY_CODE: dict[str, Plan] = {plan.code: plan for plan in PLANS}


def get(code: str) -> Plan | None:
    return BY_CODE.get(code)


class PlanRow(Base):
    """The per-environment half of a plan: what Razorpay calls it.

    ⚠️ A RAZORPAY PLAN ID IS ISSUED PER RAZORPAY ACCOUNT, SO TEST MODE AND LIVE
    MODE PRODUCE DIFFERENT IDS FOR THE SAME PLAN. `plan_Lskd8392jf` in test is
    meaningless in live. Hardcoding one beside the definitions above would mean
    whichever environment it did not come from charges against a plan that does
    not exist there — and the first evidence of that is a FAILED CHARGE ON A
    REAL RESTAURANT, not a failing test.

    So it lives in a table instead. §69 already gives `nokvo_dev` and
    `nokvo_prod` separate databases, so the test id and the live id are never in
    the same place and no mapping has to be maintained by hand.

    `python -m app.billing.sync_plans` writes these rows. `app/billing/plans.py`
    verifies them at startup rather than trusting them.
    """

    __tablename__ = "plans"

    #: The code from `PLANS`. The join key between the definition and the id.
    code: Mapped[str] = mapped_column(String(32), primary_key=True)

    #: What Razorpay calls this plan IN THIS ENVIRONMENT. Null until
    #: `sync_plans` has run, which is also what "billing is not set up yet"
    #: looks like to every caller.
    razorpay_plan_id: Mapped[str | None] = mapped_column(String(64))

    #: Copied at sync time so a mismatch between what we think we sell and what
    #: Razorpay will charge is visible without a round trip. Compared, never
    #: used to charge.
    razorpay_amount_paise: Mapped[int | None] = mapped_column(BigInteger)

    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    @property
    def plan(self) -> Plan | None:
        """The definition this row carries an id for."""
        return BY_CODE.get(self.code)
