"""Applying what Razorpay says to what we hold.

⚠️ THE WEBHOOK IS THE AUTHORITY ON MONEY, NEVER THE BROWSER AND NEVER THE
CREATE CALL. Everything in this module is driven by a signed event, for the same
reason the wallet is: a client saying "payment succeeded" is a client claiming
something only the payment provider can attest to.

⚠️ AND A FAILED CHARGE DOES NOT SWITCH A KITCHEN OFF. `past_due` is a marker and
a warning, not a shutdown. A charge fails for reasons that have nothing to do
with willingness to pay — a bank outage, a daily limit, a mandate that lapsed
when a card was reissued — and a kitchen discovering mid-dinner that its bot has
stopped answering diners is a far worse outcome than a week of unpaid service.
It is the DINERS who notice first, and they did nothing wrong.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import subscriptions as api
from app.models import Subscription, SubscriptionStatus

log = logging.getLogger("nokvo.billing")

#: Razorpay's own vocabulary, mapped onto ours. Anything not listed leaves the
#: status alone — see `read_event`, which already refuses to deliver events
#: nobody has reasoned about.
_STATUS = {
    api.ACTIVATED: SubscriptionStatus.active,
    api.CHARGED: SubscriptionStatus.active,
    api.HALTED: SubscriptionStatus.halted,
    api.CANCELLED: SubscriptionStatus.cancelled,
    api.PENDING: SubscriptionStatus.past_due,
}


async def apply_event(
    db: AsyncSession, event: str, entity: dict
) -> Subscription | None:
    """Move one subscription according to one signed event.

    Returns the row it touched, or None if the event names a subscription this
    deployment does not know about — which is normal when test and live keys
    point at the same webhook, and is not an error.
    """
    razorpay_id = entity.get("id")
    row = await db.scalar(
        select(Subscription).where(
            Subscription.razorpay_subscription_id == razorpay_id
        )
    )
    if row is None:
        # ⚠️ NOT AN ERROR AND NOT A 4xx. Razorpay retries anything it is told
        # failed, so returning an error for an id we simply do not have would
        # produce a permanent retry loop over somebody else's subscription.
        log.info("billing: ignoring %s for unknown subscription %s", event, razorpay_id)
        return None

    before = row.status
    target = _STATUS.get(event)

    if event == api.CHARGED:
        # ⚠️ THE ONLY PLACE MONEY IS RECORDED AS COLLECTED. `charges_collected`
        # is the honest answer to "have they paid?", and it is incremented here
        # and nowhere else.
        row.charges_collected += 1
        row.last_charge_at = datetime.now(UTC)
        amount = _amount(entity)
        if amount is not None:
            row.last_charge_paise = amount
        # A success clears the marker, so `past_due_since` means "currently
        # behind" rather than "was ever behind".
        row.past_due_since = None

    if event == api.PENDING and row.past_due_since is None:
        row.past_due_since = datetime.now(UTC)

    if target is not None:
        # ⚠️ A CANCELLED OR HALTED SUBSCRIPTION IS NOT REVIVED BY A LATE
        # `charged`. Razorpay can deliver events out of order, and a stale
        # success arriving after a cancellation must not put a restaurant back
        # on a plan somebody ended.
        terminal = (SubscriptionStatus.cancelled, SubscriptionStatus.halted)
        if before in terminal and target is SubscriptionStatus.active:
            log.warning(
                "billing: ignoring a late %s for subscription %s, which is %s",
                event, razorpay_id, before.value,
            )
        else:
            row.status = target

    row.last_checked_at = datetime.now(UTC)
    await db.commit()

    if before is not row.status:
        log.warning(
            "billing: restaurant %s moved %s -> %s on %s",
            row.restaurant_id, before.value, row.status.value, event,
        )
    return row


def _amount(entity: dict) -> int | None:
    """What was charged, in paise, if the event says.

    Razorpay reports subscription amounts in a few shapes depending on the
    event; this reads the ones that are actually present rather than assuming
    one, and returns None instead of guessing.
    """
    for key in ("amount", "paid_amount"):
        value = entity.get(key)
        if isinstance(value, int) and value > 0:
            return value
    plan = entity.get("plan") or {}
    item = plan.get("item") or {}
    value = item.get("amount")
    return value if isinstance(value, int) and value > 0 else None


async def start(
    db: AsyncSession, subscription: Subscription, *, notify_phone: str | None
) -> Subscription:
    """Create the Razorpay subscription for a row we already hold.

    ⚠️ SEPARATE FROM ONBOARDING ON PURPOSE. Creating the restaurant and calling
    Razorpay are two different failure modes: the first must be atomic, the
    second is a network call to somebody else's API that can fail for a week
    without anybody being at fault. Onboarding writes the row in
    `pending_mandate` and this runs afterwards — so a Razorpay outage delays a
    mandate rather than blocking a kitchen from opening.
    """
    from app.models import PlanRow
    from app.models.plan import BY_CODE

    plan = BY_CODE.get(subscription.plan_code)
    if plan is None:
        raise api.RazorpayError(f"{subscription.plan_code!r} is not a known plan")

    row = await db.get(PlanRow, subscription.plan_code)
    if row is None or not row.razorpay_plan_id:
        raise api.RazorpayError(
            f"{subscription.plan_code!r} has no Razorpay plan id in this "
            f"environment. Run `python -m app.billing.sync_plans`."
        )

    created = await api.create_subscription(
        plan_id=row.razorpay_plan_id,
        months=plan.months,
        restaurant_id=subscription.restaurant_id,
        notify_phone=notify_phone,
    )
    subscription.razorpay_subscription_id = created.get("id")
    subscription.razorpay_short_url = created.get("short_url")
    subscription.last_checked_at = datetime.now(UTC)
    await db.commit()
    log.info(
        "billing: subscription %s created for restaurant %s",
        subscription.razorpay_subscription_id, subscription.restaurant_id,
    )
    return subscription
