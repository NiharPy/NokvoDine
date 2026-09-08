"""What kind of WhatsApp message we sent, in Meta's own words.

Meta divides every outbound message into four categories — **service**,
**marketing**, **utility**, **authentication** — and those four are what the
invoice is built from. This table is one row per outbound message, carrying the
category Meta assigned it.

THE CATEGORY IS NOT OURS TO DECIDE, AND THAT IS THE WHOLE DESIGN.

It would be easy to classify at send time: a template named `nokvo_login_code`
is obviously authentication, a free-form text reply is obviously service. Easy,
and wrong in the way that costs money quietly. The category that gets billed is
the one **Meta** assigns, and it turns on facts the send path does not hold —
whether the 24-hour customer service window was actually open when the message
landed, which category the template was APPROVED under (not the one it was
submitted under), and whether the message qualified for a free entry point. A
locally-derived tally would agree with the invoice right up until the month it
mattered.

So the source is `pricing.category` on the **status webhook**, which is the same
discipline `app/identity/whatsapp.py:record_status` already applies to delivery:
a 200 from Graph means "queued", and the provider is the only party that knows
anything more. `app/api/webhooks.py:handle_statuses` is where it arrives.

ONE ROW PER MESSAGE, NOT PER STATUS. Meta reports `sent`, then `delivered`, then
`read` for the same message, and each of those carries the same `pricing` block.
Counting statuses would triple every number on the page. `provider_message_id`
is UNIQUE, so the insert failing IS the deduplication — the same mechanism
`processed_messages` uses inbound and `notifications.event_key` uses outbound.

`billable` IS A SEPARATE COLUMN FROM `category`, because the two stopped
agreeing. Service conversations became free on 2025-11-01 and free entry points
have always been free, so "how many service messages" and "how many service
messages we paid for" are different questions, and a page that answers only the
first is a page nobody checks against an invoice.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class MessageCategory(str, enum.Enum):
    """Meta's four billing categories, plus the honest fifth.

    ⚠️ `unknown` IS NOT A CATEGORY META HAS. It is what a status carrying no
    `pricing` block gets recorded as, and it exists so the gap is countable
    rather than invisible. The alternatives were both worse: dropping the row
    makes the tracker silently under-report, and guessing a category makes it
    confidently wrong. A visible `unknown` column is how somebody notices that
    a provider stopped passing pricing through — see
    `app/messaging/usage.py`, which is the only place that writes it.
    """

    service = "service"
    marketing = "marketing"
    utility = "utility"
    authentication = "authentication"
    unknown = "unknown"


#: The four Meta actually bills on, in the order the console shows them. Derived
#: from nothing — this IS the taxonomy — but kept as a tuple so the API and the
#: aggregation cannot disagree about which members are real categories and which
#: is the catch-all.
BILLED_CATEGORIES = (
    MessageCategory.service,
    MessageCategory.marketing,
    MessageCategory.utility,
    MessageCategory.authentication,
)


#: What Meta calls the international authentication rate. Folded into
#: `authentication` rather than given a fifth column: it is the same category at
#: a different price, and a console tab that splits it would be answering a
#: question about rate cards rather than about message types.
_AUTHENTICATION_ALIASES = frozenset(
    {"authentication", "authentication_international", "authentication-international"}
)


def category_of(raw: str | None) -> MessageCategory:
    """Meta's `pricing.category` string, as one of ours.

    Unrecognised values land on `unknown` rather than raising. This runs inside
    a webhook handler that must never lose the rest of an envelope over one
    surprising field, and Meta has added category names before.
    """
    if not raw:
        return MessageCategory.unknown
    value = str(raw).strip().lower()
    if value in _AUTHENTICATION_ALIASES:
        return MessageCategory.authentication
    try:
        return MessageCategory(value)
    except ValueError:
        return MessageCategory.unknown


def _now() -> datetime:
    return datetime.now(UTC)


class MessageUsage(Base):
    __tablename__ = "whatsapp_message_usage"
    __table_args__ = (
        # The deduplication mechanism, not an index for speed. Three statuses
        # arrive for one message; the second and third must not become rows.
        UniqueConstraint("provider_message_id", name="uq_message_usage_provider_msg_id"),
        # The console reads "last N days, grouped by category" and "last N days,
        # grouped by restaurant". Both start from the time bound, so it leads.
        Index("ix_message_usage_occurred", "occurred_at"),
        Index("ix_message_usage_restaurant_occurred", "restaurant_id", "occurred_at"),
        Index("ix_message_usage_category_occurred", "category", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: WhatsApp's `wamid.…` for the message WE sent. Globally unique per Meta,
    #: so it is not scoped by restaurant — same reasoning as
    #: `processed_messages.provider_message_id` inbound.
    provider_message_id: Mapped[str] = mapped_column(String(200))

    #: ⚠️ NULLABLE, AND A NULL IS MEANINGFUL. The platform bot's own number
    #: belongs to no tenant by definition (`app/channels/routing.py`), and a
    #: sign-in code sent from it is a real message on a real invoice. Dropping
    #: those rows would hide NOKVO's own spend, which is the one line item
    #: nobody else is watching.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
    #: Kept alongside `restaurant_id` because it survives the SET NULL above,
    #: and because it is what a null restaurant has to be diagnosed from.
    phone_number_id: Mapped[str | None] = mapped_column(String(64))
    recipient_wa_id: Mapped[str | None] = mapped_column(String(32))

    category: Mapped[MessageCategory] = mapped_column(
        Enum(MessageCategory, name="message_category", native_enum=False),
        default=MessageCategory.unknown,
    )
    #: Meta's own `pricing.billable`. See the module docstring — this is not
    #: derivable from `category`.
    billable: Mapped[bool] = mapped_column(Boolean, default=False)
    #: `PMP` (per-message) or `CBP` (the retired conversation-based model).
    #: Recorded because the day it changes is a day the numbers move for a
    #: reason that has nothing to do with how much we sent.
    pricing_model: Mapped[str | None] = mapped_column(String(16))
    #: `regular`, `free_customer_service`, `free_entry_point`. The reason a
    #: billable=False row is free, which is the first thing anybody asks.
    pricing_type: Mapped[str | None] = mapped_column(String(40))

    #: The last status seen for this message. Updated in place as `sent` →
    #: `delivered` → `read` arrive, so a category tally and a failure count come
    #: off the same row rather than out of two tables that could disagree.
    status: Mapped[str] = mapped_column(String(16), default="")

    #: Meta's own timestamp for the FIRST status seen, not our clock. A webhook
    #: retried across midnight would otherwise land the message on the wrong day
    #: in a daily chart.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
