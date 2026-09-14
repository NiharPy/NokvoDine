"""Composing a campaign, freezing its audience, and taking the payment.

The lifecycle, and what each step is allowed to change:

    draft             message and segment. Nothing is charged, nothing frozen.
    awaiting_payment  audience FROZEN, amount fixed. Editing is refused.
    paid              PayU's webhook confirmed it. `sender.py` takes over.

⚠️ **THE WEBHOOK MARKS A CAMPAIGN PAID. THE BROWSER RETURN NEVER DOES.** §124
already draws this line for subscriptions and the reason is unchanged: the
return URL is a redirect the payer's browser follows, and a browser is not
evidence. The return page reads state; it does not write it.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.marketing import audience, pricing, service
from app.marketing.templates import BY_KEY, MAX_MESSAGE
from app.models.campaign import (
    REFUNDABLE,
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    RecipientStatus,
)

log = logging.getLogger("nokvo.marketing.campaigns")


class CampaignError(Exception):
    """Something the owner can fix, said in words they can act on."""


def txnid_for(campaign_id: int, on: date | None = None) -> str:
    """Our id for this payment. ⚠️ At most 25 characters at PayU's end.

    `mk<id>-<yymm>-<8 hex>`, mirroring `billing/schedule.py:txnid_for` — and
    **the `mk` prefix is load-bearing**. `app/api/billing.py` routes an
    incoming PayU callback by it: `nk` is a subscription charge, `mk` is a
    campaign. Without a prefix the two would be told apart by querying both
    tables and hoping only one matched.

    ⚠️ THE RANDOM SUFFIX IS NOT DECORATION, for the reason its sibling states: a
    txnid must be unique per merchant forever, including across a dropped
    development database, and PayU's refusal for a duplicate does not say that
    is what happened.
    """
    when = on or datetime.now(UTC).date()
    return f"mk{campaign_id}-{when:%y%m}-{secrets.token_hex(4)}"


def is_campaign_txnid(txnid: str | None) -> bool:
    return bool(txnid) and txnid.startswith("mk")


async def require_plan(db: AsyncSession, restaurant_id: int) -> None:
    """Refuse a restaurant whose plan does not include marketing.

    ⚠️ `app/models/plan.py` SELLS THIS FROM `marketing_3` UPWARD and nothing was
    checking. Every restaurant could compose and send regardless of what they
    pay for, which is a plan tier that exists only on the pricing page.

    ⚠️ IT READS `Plan.marketing`, NEVER THE `unlock` HEADLINE. `visibility_9`
    and `growth_12` both include marketing and neither says the word in that
    string — matching on it would have refused the two most expensive plans on
    the sheet, which is a worse bug than the one this gate closes.

    ⚠️ AND AN ABSENT SUBSCRIPTION IS A REFUSAL, NOT A PASS. `basic_1` is the
    cheapest real plan; a restaurant with no row at all has bought less than
    that, and failing open here would make the gate decorative for exactly the
    accounts most likely to be mid-onboarding.
    """
    from app.models.plan import BY_CODE
    from app.models.subscription import Subscription

    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    plan = BY_CODE.get(row.plan_code) if row else None
    if plan is None or not plan.marketing:
        current = plan.label if plan else "your current plan"
        raise CampaignError(
            f"Marketing is not included in {current}. "
            "The 3-month plan and above unlock it."
        )


async def create(
    db: AsyncSession,
    restaurant_id: int,
    *,
    shape_key: str,
    message: str,
    filters: audience.Filter,
) -> Campaign:
    """A draft. Nothing is frozen and nothing is owed.

    ⚠️ THE SHAPE IS CHECKED AGAINST WHAT META HAS APPROVED FOR THIS RESTAURANT,
    not against the catalogue. `templates.SHAPES` is what exists; `sendable` is
    what this WABA may actually send today, which is a much smaller claim and
    the only one worth letting somebody compose against.
    """
    await require_plan(db, restaurant_id)

    approved = await service.sendable(db, restaurant_id)
    if shape_key not in approved:
        shape = BY_KEY.get(shape_key)
        raise CampaignError(
            f"“{shape.label}” is not approved on your WhatsApp number yet."
            if shape
            else "That message type does not exist."
        )

    body = " ".join((message or "").split())
    if not body:
        raise CampaignError("Write the message first.")
    if len(body) > MAX_MESSAGE:
        raise CampaignError(
            f"That is {len(body)} characters; the limit is {MAX_MESSAGE}."
        )

    campaign = Campaign(
        restaurant_id=restaurant_id,
        shape_key=shape_key,
        message=body,
        segment=filters.segment.value,
        segment_params=json.dumps(
            {
                "days": filters.days,
                "orders": filters.orders,
                "spend_paise": filters.spend_paise,
                "dish": filters.dish,
            },
            separators=(",", ":"),
        ),
        segment_label=filters.describe()[:200],
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


def filters_of(campaign: Campaign) -> audience.Filter:
    """Rebuild the segment from what was stored, for a re-quote."""
    params = json.loads(campaign.segment_params or "{}")
    return audience.Filter(
        segment=audience.Segment(campaign.segment),
        days=int(params.get("days", 30)),
        orders=int(params.get("orders", 3)),
        spend_paise=int(params.get("spend_paise", 100_000)),
        dish=str(params.get("dish", "")),
    )


async def available_credit(
    db: AsyncSession, restaurant_id: int, *, for_update: bool = False
) -> int:
    """Unspent money from earlier campaigns, in paise.

    ⚠️ A LEDGER QUESTION ANSWERED BY SUBTRACTION, not a balance column. Every
    campaign records what it credited and what it consumed, so the total is
    derivable and cannot disagree with the rows it is derived from —
    `app/core/limits.py` takes the same position about reading `llm_calls`
    rather than keeping a second tally.

    ⚠️ **`for_update` IS HOW THE SAME RUPEE IS NOT SPENT TWICE.** Two campaigns
    frozen at the same moment both read this balance, both apply it, and the
    restaurant gets double the credit it earned. `freeze` passes True; a
    read-only caller — the console's `/ready` — passes False, because taking
    write locks on every page load would serialise reads for no reason.
    """
    query = select(Campaign.credited_paise, Campaign.credit_applied_paise).where(
        Campaign.restaurant_id == restaurant_id
    )
    if for_update:
        query = query.with_for_update()
    rows = (await db.execute(query)).all()
    credited = sum(int(row[0] or 0) for row in rows)
    applied = sum(int(row[1] or 0) for row in rows)
    return max(0, credited - applied)


async def freeze(db: AsyncSession, campaign: Campaign) -> Campaign:
    """Snapshot the audience, fix the price, and open the payment page.

    ⚠️ **THIS IS THE MOMENT THE NUMBER STOPS MOVING.** `audience.count()` is
    live: somebody opts out, a new diner ticks the box, an order ages past a
    segment boundary. Pricing off a live count and then sending to a live count
    would charge one number and send another, and nobody could say afterwards
    which was correct. The rows written here are both the bill and the send
    list.

    ⚠️ AND THE TEMPLATE IS RE-CHECKED. Meta can pause a template between the
    draft and the payment page; refusing here costs the owner a sentence, while
    refusing after payment costs them money and us the explanation.
    """
    if campaign.status is not CampaignStatus.draft:
        raise CampaignError("This campaign has already been priced.")

    # Re-checked, because a subscription can lapse between the draft and the
    # payment page — and this is the step that takes money.
    await require_plan(db, campaign.restaurant_id)

    # ⚠️ RE-READ FROM META, NOT FROM OUR CACHE. `sendable` is a database query,
    # so without this the check below would pass on a status that may be minutes
    # old — and the window it leaves open is exactly the one where a template
    # was paused and a restaurant is about to pay to use it. This is the step
    # that takes money; it gets the fresh answer.
    try:
        await service.refresh(db, campaign.restaurant_id, force=True)
    except Exception:  # noqa: BLE001 — a stale status beats an unusable page
        log.exception(
            "could not re-read template status for restaurant %s before payment",
            campaign.restaurant_id,
        )

    approved = await service.sendable(db, campaign.restaurant_id)
    if campaign.shape_key not in approved:
        raise CampaignError(
            "That message type is no longer approved on your WhatsApp number."
        )

    people = await audience.recipients(
        db, campaign.restaurant_id, filters_of(campaign)
    )
    quote = pricing.quote(len(people))

    for person in people:
        db.add(
            CampaignRecipient(
                campaign_id=campaign.id, wa_id=person.wa_id, name=person.name[:60]
            )
        )

    credit = min(
        await available_credit(db, campaign.restaurant_id, for_update=True),
        quote.amount_paise,
    )

    campaign.recipients_quoted = quote.recipients
    campaign.price_paise_each = quote.price_paise_each
    campaign.amount_paise = quote.amount_paise - credit
    campaign.credit_applied_paise = credit
    campaign.txnid = txnid_for(campaign.id)
    campaign.status = CampaignStatus.awaiting_payment

    await db.commit()
    await db.refresh(campaign)
    log.info(
        "campaign %s frozen: %d recipients, %d paise (credit %d)",
        campaign.id, quote.recipients, campaign.amount_paise, credit,
    )
    return campaign


async def mark_paid(
    db: AsyncSession, campaign: Campaign, *, payment_id: str | None
) -> Campaign:
    """PayU confirmed it. Idempotent.

    ⚠️ IDEMPOTENT BECAUSE PAYU DELIVERS A WEBHOOK MORE THAN ONCE, and because
    the browser return may arrive alongside it. A second call must not restart
    a campaign that is already sending, or reset counters on one that has
    finished.
    """
    if campaign.status is not CampaignStatus.awaiting_payment:
        log.info(
            "campaign %s is %s; payment confirmation ignored",
            campaign.id, campaign.status.value,
        )
        return campaign
    campaign.status = CampaignStatus.paid
    campaign.paid_at = datetime.now(UTC)
    campaign.gateway_payment_id = payment_id
    await db.commit()
    log.info("campaign %s paid", campaign.id)
    return campaign


async def cancel(db: AsyncSession, campaign: Campaign) -> Campaign:
    """Abandon a campaign that has not been paid for.

    ⚠️ THE FROZEN ROWS GO WITH IT. Leaving them would make a later re-freeze
    collide on `uq_campaign_recipient` and, worse, make the campaign look like
    it had an audience it never sent to.

    ⚠️ A `DELETE` RATHER THAN `campaign.recipients.clear()`. Touching the
    relationship lazy-loads it, and a lazy load on an AsyncSession raises
    `MissingGreenlet` — SQLAlchemy's way of saying IO happened where the async
    machinery could not follow. Every collection in this module is reached by
    an explicit query for that reason.
    """
    if campaign.status not in (CampaignStatus.draft, CampaignStatus.awaiting_payment):
        raise CampaignError("This campaign has been paid for and cannot be cancelled.")
    campaign.status = CampaignStatus.cancelled
    await db.execute(
        delete(CampaignRecipient).where(CampaignRecipient.campaign_id == campaign.id)
    )
    await db.commit()
    return campaign


async def settle(db: AsyncSession, campaign: Campaign) -> int:
    """Credit back everything that was paid for and not delivered.

    ⚠️ **AT THE SNAPSHOTTED PRICE, NOT TODAY'S.** A campaign paid at ₹1.50 is
    credited at ₹1.50 even if the rate card has moved since — otherwise a price
    rise would quietly hand restaurants more credit than they paid, and a cut
    would short them.

    Returns the paise credited.
    """
    refundable = int(
        (
            await db.execute(
                select(func.count(CampaignRecipient.id)).where(
                    CampaignRecipient.campaign_id == campaign.id,
                    CampaignRecipient.status.in_(REFUNDABLE),
                )
            )
        ).scalar_one()
    )
    campaign.credited_paise = refundable * campaign.price_paise_each
    campaign.finished_at = datetime.now(UTC)
    campaign.status = (
        CampaignStatus.failed
        if campaign.sent_count == 0 and refundable
        else CampaignStatus.sent
    )
    await db.commit()
    if campaign.credited_paise:
        log.info(
            "campaign %s credited %d paise for %d undelivered recipients",
            campaign.id, campaign.credited_paise, refundable,
        )
    return campaign.credited_paise


async def progress(db: AsyncSession, campaign: Campaign) -> dict[str, int]:
    """Counts straight from the recipient rows, for the console and for tests."""
    rows = await db.execute(
        select(CampaignRecipient.status, func.count(CampaignRecipient.id))
        .where(CampaignRecipient.campaign_id == campaign.id)
        .group_by(CampaignRecipient.status)
    )
    counts = {status.value: 0 for status in RecipientStatus}
    for status, count in rows:
        key = status.value if hasattr(status, "value") else str(status)
        counts[key] = int(count)
    return counts
