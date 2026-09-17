"""Whether a kitchen may open for the first time. One predicate, two writers.

⚠️ THIS IS A DIFFERENT QUESTION FROM `Subscription.serving`, AND CONFLATING THE
TWO IS WHAT MADE §124's DECISIONS LOOK CONTRADICTORY. They are asked at
different moments about different things:

    may a kitchen KEEP working?      Subscription.serving / SERVING
    may a kitchen OPEN, first time?  golive.ready_to_open

§71.6 answered the first one and its answer stands: a charge that fails later
does not switch a live kitchen off, because a bank outage is not a decision to
stop paying and it is the diners who would notice first. §124 answers the second
one, which nobody had asked before, and answers it strictly: nothing trades
before the money has moved once.

⚠️ SO THIS IS ONE-WAY. `open_if_ready` writes `accepts_orders = True` and
NOTHING IN `app/billing/` EVER WRITES IT FALSE. That is not an oversight to be
tidied up later — it is the mechanism by which §71.6 survives §124. A future
reader who adds a "shut them off when past_due" branch here would be reversing a
decision this module exists to protect, and should read §71.6 first.

⚠️ AND IT TAKES BOTH FACTS, SO NEITHER WRITER CAN OPEN A KITCHEN ALONE.
Acceptance and payment arrive in either order, minutes or days apart, through
two unrelated routes. Whichever lands second opens the kitchen; the one that
lands first opens nothing. That is why the predicate is pure and lives here
rather than as an `if` in each route — two copies of a two-term condition is how
one of them ends up with one term.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Restaurant, Subscription, SubscriptionStatus
from app.models.subscription import SERVING
from app.models.terms import CURRENT_VERSION, TermsAcceptance

log = logging.getLogger("nokvo.billing.golive")

#: Statuses no payment will rescue. Distinguished from `pending_mandate` in
#: `why_not`, because the two have completely different remedies.
_ENDED = (SubscriptionStatus.cancelled, SubscriptionStatus.halted)


def paid(subscription: Subscription | None) -> bool:
    """Whether money has actually arrived for this subscription.

    ⚠️ KEYED ON A COLLECTED CHARGE, NOT ON `status == active`. A status is a
    summary, and a summary is something a later refactor or an operator could
    set; `charges_collected` is only ever incremented from a verified PayU
    capture with a `mihpayid` behind it, which is the honest answer to "have
    they paid?" — the phrasing `app/models/subscription.py` already uses for it.

    Both halves matter. A `cancelled` subscription that collected twelve charges
    last year has paid, but is not entitled to open a kitchen today.
    """
    if subscription is None:
        return False
    return subscription.charges_collected >= 1 and subscription.status in SERVING


def trialling(subscription: Subscription | None) -> bool:
    """Inside an unexpired free trial.

    ⚠️ ASKED OF THE SUBSCRIPTION, WHICH CHECKS BOTH THE STATUS AND THE CLOCK.
    A late sweep must not extend an entitlement — see `Subscription.trialling`.
    """
    return subscription is not None and subscription.trialling


def entitled(subscription: Subscription | None) -> bool:
    """Whether this subscription may open a kitchen at all.

    ⚠️ **THIS IS WHERE §124's RULE IS REVERSED, AND IT IS THE ONLY PLACE.**
    "Nothing trades before the money has moved once" is still exactly what
    `paid()` means and `paid()` is untouched; what this adds is a second,
    time-boxed, once-per-restaurant way in.

    ⚠️ SO DO NOT WIDEN `paid()` TO INCLUDE A TRIAL. Everything that asks "has
    this restaurant actually paid us" — `why_not`, the reports, anything added
    later — would start answering yes for a restaurant that has paid nothing,
    and the distinction this function exists to draw would be gone.
    """
    return paid(subscription) or trialling(subscription)


def ready_to_open(*, terms_accepted: bool, subscription: Subscription | None) -> bool:
    """The whole gate, as one expression with no side effects.

    ⚠️ **TERMS ARE STILL REQUIRED ON A TRIAL.** Nothing about paying nothing
    makes the agreement optional — it is the document that says what NOKVO may
    do with their menu, their diners and their money, and a trial restaurant
    takes real orders from real people.
    """
    return terms_accepted and entitled(subscription)


async def terms_accepted(db: AsyncSession, restaurant_id: int) -> bool:
    """Whether the CURRENT agreement has been accepted for this restaurant.

    Version-sensitive on purpose: a row for an older version is history, not
    consent to the text in force — the reading `app/api/terms.py` already takes
    when it decides whether to open a kitchen.
    """
    accepted = await db.scalar(
        select(TermsAcceptance.accepted_at).where(
            TermsAcceptance.restaurant_id == restaurant_id,
            TermsAcceptance.version == CURRENT_VERSION,
            TermsAcceptance.accepted_at.is_not(None),
        )
    )
    return accepted is not None


async def open_if_ready(
    db: AsyncSession,
    restaurant: Restaurant,
    *,
    accepted: bool | None = None,
    subscription: Subscription | None = None,
) -> bool:
    """Open the kitchen if both facts now hold. Returns whether it just opened.

    ⚠️ DOES NOT COMMIT. The caller owns the transaction, exactly as
    `app/wallet/service.py` does — and here that is load-bearing rather than
    stylistic: both call sites need the flip to land in the SAME transaction as
    the fact that caused it, so there is no instant at which a restaurant is
    serving without the agreement, or has paid without being let in.

    `accepted` and `subscription` are accepted as arguments so a caller that
    already holds the row in its transaction does not re-read it — and, more
    importantly, so a caller mid-transaction is not handed a stale answer by a
    second query.
    """
    if restaurant.accepts_orders:
        return False

    if accepted is None:
        accepted = await terms_accepted(db, restaurant.id)
    if subscription is None:
        subscription = await db.scalar(
            select(Subscription).where(
                Subscription.restaurant_id == restaurant.id
            )
        )

    if not ready_to_open(terms_accepted=accepted, subscription=subscription):
        return False

    restaurant.accepts_orders = True
    log.warning(
        "restaurant %s now accepts orders — terms %s accepted and %s on %s",
        restaurant.id,
        CURRENT_VERSION,
        (
            f"a free trial until {subscription.trial_ends_at}"
            if trialling(subscription)
            else f"{subscription.charges_collected if subscription else 0} "
            "charge(s) collected"
        ),
        subscription.plan_code if subscription else "?",
    )
    return True


def why_not(*, terms_accepted: bool, subscription: Subscription | None) -> str | None:
    """What is still missing, in words a rep can act on. None when nothing is.

    The console shows this rather than a bare "not open yet", because the two
    outstanding facts have entirely different remedies: one is a link to resend
    to the owner, the other is a payment to complete.
    """
    if subscription is None:
        return "This restaurant has no subscription."
    missing = []
    if not terms_accepted:
        missing.append("the owner has not accepted the terms")
    # ⚠️ `entitled`, NOT `paid` — a trialling restaurant is not missing a
    # payment, it simply has not made one yet and is not required to. Reporting
    # "the first payment has not been collected" at a rep standing in front of a
    # trading restaurant is how somebody ends up taking a card over the phone
    # for a week nobody is charging for.
    if not entitled(subscription):
        # ⚠️ `pending_mandate` IS REPORTED AS A MISSING PAYMENT, NOT AS A
        # STATUS. It is not in `SERVING`, but naming it at a rep would be
        # jargon for "they have not paid yet" — which is the actionable thing
        # and has an obvious remedy. Only an ENDED subscription is worth
        # naming, because its remedy is entirely different.
        if subscription.status in _ENDED:
            missing.append(f"the subscription is {subscription.status.value}")
        else:
            missing.append("the first payment has not been collected")
    if not missing:
        return None
    return " and ".join(missing).capitalize() + "."
