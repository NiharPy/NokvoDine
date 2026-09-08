"""Recording which of Meta's four categories each outbound message fell into.

The write half of `app/models/message_usage.py`; read
`/api/ultra/messages`. Called from `app/api/webhooks.py:handle_statuses`,
which is where Meta tells us what it charged us for.

WHY IT SITS ON THE STATUS WEBHOOK AND NOT ON THE SEND PATH is the model's
docstring at length, and the short version is that the category is Meta's
verdict, not our intention. A template we submitted as `utility` and Meta
APPROVED as `marketing` bills as marketing, and the send path has no way to
know that.

TWO STATUSES, ONE ROW. `sent`, `delivered` and `read` all arrive for the same
message carrying the same `pricing` block. The first one inserts; the rest only
move `status` forward, so a page counting rows is counting MESSAGES.

⚠️ NEVER RAISES INTO THE CALLER. Meta has its 200 already, so there is no retry
— an exception here would lose the tally AND the delivery status behind it in
the same envelope. Everything is wrapped, and a failure is a log line.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import routing
from app.models.message_usage import MessageUsage, category_of

log = logging.getLogger("nokvo.messaging.usage")

#: Statuses that supersede one another, weakest first. A webhook is not
#: guaranteed to arrive in order — `read` can land before `delivered` — so
#: `status` moves by rank rather than by arrival, or a message would be shown
#: regressing from read to sent.
_RANK = {"": 0, "sent": 1, "delivered": 2, "read": 3, "failed": 4}


def _when(status: dict) -> datetime:
    """Meta's own timestamp for this status, falling back to our clock.

    ⚠️ THEIRS, NOT OURS, because a retry delivered after midnight would
    otherwise put the message on the wrong day of the daily chart — and a
    retried webhook is exactly the case where the two clocks disagree most.
    Seconds since the epoch, as a string, in Meta's envelopes.
    """
    raw = status.get("timestamp")
    try:
        return datetime.fromtimestamp(int(raw), UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


async def record(db: AsyncSession, phone_number_id: str | None, status: dict) -> None:
    """Tally one delivery status against the message it belongs to. COMMITS.

    Idempotent on `provider_message_id`: the second and third status for one
    message update it rather than counting again.
    """
    message_id = status.get("id") or ""
    if not message_id:
        return

    state = str(status.get("status") or "")
    pricing = status.get("pricing") or {}
    category = category_of(pricing.get("category"))

    existing = (
        await db.execute(
            select(MessageUsage).where(
                MessageUsage.provider_message_id == message_id
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        _advance(existing, state, category, pricing)
        await db.commit()
        return

    # ⚠️ RESOLVED, BUT A NULL IS KEPT. The platform bot's number belongs to no
    # tenant by definition and its sign-in codes are still billed — see the
    # `restaurant_id` comment on the model.
    restaurant_id = await routing.resolve_tenant(db, phone_number_id)

    row = MessageUsage(
        provider_message_id=message_id,
        restaurant_id=restaurant_id,
        phone_number_id=phone_number_id,
        recipient_wa_id=(status.get("recipient_id") or None),
        category=category,
        billable=bool(pricing.get("billable")),
        pricing_model=(pricing.get("pricing_model") or None),
        pricing_type=(pricing.get("type") or None),
        status=state,
        occurred_at=_when(status),
    )

    # The constraint IS the deduplication — two replicas can be handed the same
    # retried envelope, and check-then-act has a window between them. Same
    # savepoint shape as `gate.remember_sent`, so a lost race costs nothing.
    savepoint = await db.begin_nested()
    db.add(row)
    try:
        await savepoint.commit()
    except IntegrityError:
        await savepoint.rollback()
        raced = (
            await db.execute(
                select(MessageUsage).where(
                    MessageUsage.provider_message_id == message_id
                )
            )
        ).scalar_one_or_none()
        if raced is not None:
            _advance(raced, state, category, pricing)
    await db.commit()


def _advance(row: MessageUsage, state: str, category, pricing: dict) -> None:
    """Move an existing row forward on a later status for the same message.

    ⚠️ THE CATEGORY IS ONLY EVER FILLED IN, NEVER OVERWRITTEN. Meta does not
    send `pricing` on every status, so a `read` with no pricing block must not
    demote a message that arrived classified — it would silently move counts
    into `unknown`. An `unknown` row learning its real category later is the
    one direction that is an improvement.
    """
    from app.models.message_usage import MessageCategory

    if _RANK.get(state, 0) > _RANK.get(row.status, 0):
        row.status = state
    if row.category is MessageCategory.unknown and category is not MessageCategory.unknown:
        row.category = category
        row.billable = bool(pricing.get("billable"))
        row.pricing_model = pricing.get("pricing_model") or row.pricing_model
        row.pricing_type = pricing.get("type") or row.pricing_type
