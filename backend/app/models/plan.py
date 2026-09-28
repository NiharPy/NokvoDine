"""What a restaurant buys, and what it committed to.

Five plans. They differ in TERM LENGTH and in what that term unlocks — never in
the monthly price, which the pricing sheet states twice: *"The subscription
remains ₹7,500/month regardless of contract length"* and *"payment is made
monthly on the 1st. No full upfront payment required."*

⚠️ **THE SECOND HALF OF THAT IS STILL TRUE; THE FIRST IS NOW A CEILING.** A rep
may agree a monthly figure between `MIN_MONTHLY_PAISE` and `MONTHLY_PAISE` with
the owner in the room, and it is recorded on `Subscription.monthly_paise` — the
row that is billed — NOT here. A longer term still does not cost less per month;
what a longer term does is unlock more. Two restaurants on the same plan may now
pay different amounts, and that is a fact about two negotiations rather than
about the plan.

⚠️ SO A LONGER TERM IS A COMMITMENT, NOT A PREPAYMENT, and the two must not be
confused anywhere downstream. A 12-month plan does not mean ₹90,000 was
collected; it means twelve monthly charges were agreed to. `contract_paise` is
carried here for the one thing it is good for — showing the owner the number
they are agreeing to — and is never a receivable, never a balance, and never
charged.

⚠️ THE DEFINITIONS ARE A CLOSED TABLE, AND UNDER PayU THEY ARE THE WHOLE TRUTH.
Same discipline as the taste vocabulary and the meal windows: what a plan IS
lives here, in code somebody can read and argue with.

There used to be a second half — a `plans` table holding what each plan was
CALLED AT RAZORPAY, because a Razorpay plan id is issued per account and the
test-mode id is meaningless in live. PayU's standing-instruction model has no
remote plan object at all: `si_details` carries the billing amount and the cycle
inline on the mandate itself, so there is nothing to name, nothing to sync and
nothing to drift. The table, `app/billing/sync_plans.py` and the startup
verification in `app/billing/plans.py` all went with it (README §124).

⚠️ THE RISK THEY GUARDED DID NOT GO WITH THEM. A test-mode credential reaching
production is still the failure that shows up first as a failed charge on a real
restaurant, so the check moved rather than vanished: `CASHFREE_MODE` is asserted
against the deployment in `app/core/deployment.py:check_settings()`, which
refuses to boot at all rather than logging and continuing.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The most a restaurant can be signed up for, and the price every plan quoted
#: when there was only one.
#:
#: ⚠️ **NO LONGER THE ONLY PRICE, AND STILL NOT A FIELD ON `Plan`.** A rep may
#: now agree anything from `MIN_MONTHLY_PAISE` to this, per restaurant, during
#: onboarding — so the negotiated figure lives on the SUBSCRIPTION, which is
#: the row that is actually billed. Putting it on `Plan` would have made the
#: five plans differ in price, which they still do not: they differ in term and
#: in what that term unlocks, exactly as before. What changed is that the price
#: is a property of the DEAL rather than of the catalogue.
#:
#: ⚠️ AND IT IS THE CEILING, WHICH MEANS NOBODY CAN BE SIGNED UP FOR MORE THAN
#: THEY COULD HAVE BEEN YESTERDAY. Every existing subscription sits exactly
#: here, and the migration says so rather than guessing.
MONTHLY_PAISE = 750_000

#: The least a rep may agree to. ⚠️ A FLOOR RATHER THAN A SUGGESTION: it is
#: enforced where the subscription is created, not only in the wizard, because
#: the wizard is one caller of that endpoint and the number it sets is the one
#: a mandate is registered against for the whole term.
MIN_MONTHLY_PAISE = 250_000


def monthly_within_bounds(paise: int) -> bool:
    """Whether a negotiated monthly price is one a rep may actually agree to."""
    return MIN_MONTHLY_PAISE <= paise <= MONTHLY_PAISE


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

    #: ⚠️ TRUE WHERE THE SHEET PROMISES MARKETING — every plan from the 3-month
    #: one upward. A FLAG RATHER THAN A READING OF `unlock`, and the difference
    #: is not cosmetic: `visibility_9` and `growth_12` both include marketing
    #: and neither says the word in its headline, so anything that matched on
    #: that string would refuse the two most expensive plans on the sheet.
    #:
    #: `app/marketing/campaigns.py:require_plan` reads this and nothing else.
    #: Same shape, and same warning, as `priority` directly above.
    marketing: bool = False

    #: ⚠️ TRUE WHERE THE SHEET PROMISES "Customer activity/performance
    #: analytics" — every plan from the 3-month one upward, which is the same
    #: set `marketing` covers TODAY.
    #:
    #: ⚠️ **AND IT IS A SEPARATE FLAG PRECISELY BECAUSE THE SETS MATCH.** Reusing
    #: `marketing` would work until the day a plan sells one without the other,
    #: and on that day the bug is a restaurant either losing a feature it pays
    #: for or gaining one it does not. One flag meaning two things is the same
    #: mistake as reading `unlock` — which this dataclass already warns about
    #: twice — arrived at from the other direction.
    analytics: bool = False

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
        marketing=True,
        analytics=True,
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
        marketing=True,
        analytics=True,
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
        marketing=True,
        analytics=True,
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
        marketing=True,
        analytics=True,
    ),
)

BY_CODE: dict[str, Plan] = {plan.code: plan for plan in PLANS}


def get(code: str) -> Plan | None:
    return BY_CODE.get(code)
