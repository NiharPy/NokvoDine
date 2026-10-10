"""Outbound messages to a diner — queued transactionally, sent afterwards.

The third application of the outbox pattern in this codebase, for the third
time for the same reason: the message is a *consequence* of a state change,
never a precondition for it. A restaurant tapping Accept must not fail because
WhatsApp is slow.

TWO THINGS THAT LOOK LIKE DETAIL AND ARE NOT

**Postgres, not Kafka.** `outbox_events` already carries `order.status_changed`
to Event Hubs, and routing diner notifications through the same stream would be
tidier on a diagram. It is rejected because a customer-facing message must not
depend on a broker being reachable, and that is not hypothetical: on 2026-08-19 a
truncated connection string took publishing down for hours while orders kept
flowing normally. Diners would have heard nothing and nobody would have known.
Event Hubs keeps analytics and external consumers; this table keeps the diner.

**`event_key` is UNIQUE, and that is the whole idempotency story.** WhatsApp
offers no idempotency key on send — the same request twice is two messages on
someone's phone. So the row is written first and the constraint refuses the
duplicate, exactly as `processed_messages.provider_message_id` does for inbound
deliveries. The same discipline now holds at both edges of the system.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def _now() -> datetime:
    return datetime.now(UTC)


class NotificationKind(str, enum.Enum):
    """What happened. Drives the wording, and makes the log readable."""

    order_accepted = "order_accepted"
    #: A table's whole visit, itemised, when staff hit Settle (§205).
    #:
    #: ⚠️ **TWO KINDS FOR ONE ACT, AND THEY ARE NOT INTERCHANGEABLE.** The bill
    #: is something to read against what arrived at the table; the link is one
    #: button. A single message carrying both gets skimmed past the itemisation
    #: to the link — which is the half somebody disputes afterwards. Separate
    #: kinds also mean the log says which of the two failed to send.
    table_bill = "table_bill"
    table_payment_link = "table_payment_link"
    #: The table's bill has actually been paid (§211).
    #:
    #: ⚠️ **IT GOES TO EVERY PHONE AT THE TABLE, INCLUDING THE ONES THAT DID NOT
    #: PAY.** §205 settled that any member may pay and the first one does; the
    #: others are then holding a payment link that will refuse them, and without
    #: this they learn that by tapping it. `order_paid` above is the delivery
    #: equivalent and goes to one diner, because a delivery has one.
    table_bill_settled = "table_bill_settled"
    #: The diner's money arrived and the order is now with the kitchen.
    #:
    #: ⚠️ **THE CONFIRMATION THAT PLACEMENT USED TO CARRY.** Before diner
    #: payments, `CartNavigation.place` told the diner their order was with the
    #: kitchen and `new` therefore earned no message — they already had it.
    #: With payments on, placement sends a PAYMENT LINK instead, so without
    #: this a diner pays and hears nothing at all.
    #:
    #: Not `order_accepted`: that is the restaurant taking the order, which
    #: happens later and means something different.
    order_paid = "order_paid"
    order_preparing = "order_preparing"
    #: The food is cooked and waiting for a rider. Added 2026-08-30 with the
    #: `ready` kitchen state — the same argument that added `order_preparing`:
    #: a diner who is told nothing between "cooking" and "on its way" is being
    #: asked to guess for the longest stretch of the order.
    order_ready = "order_ready"
    order_out_for_delivery = "order_out_for_delivery"
    #: The food is cooked and NO COURIER WILL CARRY IT. Added 2026-09-16.
    #:
    #: ⚠️ **THIS IS NOT A RE-ADDED PROGRESS PING.** `app/orders/notify.py`
    #: deleted `ready` and `out_for_delivery` because the tracker is a live
    #: flow that shows them, and kept `cancelled` and `order_slow` because they
    #: are "the product reaching out to say something the diner cannot
    #: otherwise learn". This is the second kind: the tracker reads the ORDER,
    #: which stays `preparing` when dispatch gives up, so it says "being cooked
    #: now" indefinitely and the failure is visible only in the console.
    #:
    #: ⚠️ AND IT ANNOUNCES NOTHING ABOUT THE ORDER'S FATE, because nothing has
    #: been decided. `dispatcher._give_up` deliberately leaves the order alone
    #: — "only a human can decide what happened to real food" — so this says
    #: what is true and promises only that somebody will follow up.
    order_undeliverable = "order_undeliverable"
    order_completed = "order_completed"
    order_cancelled = "order_cancelled"
    # Sent at SLA half-time, before any auto-cancel. Mandatory rather than
    # optional: a diner whose order vanishes on a timer with no warning has been
    # ambushed by one.
    order_slow = "order_slow"
    #: A restaurant answering a support ticket the diner raised from the order
    #: tracker. The only outbound kind that is a REPLY rather than an update —
    #: which is why it is queued like the rest and subject to the same 24-hour
    #: window, even though a person wrote it.
    support_reply = "support_reply"


class NotificationStatus(str, enum.Enum):
    pending = "pending"
    sent = "sent"
    # Outside Meta's 24-hour customer service window. NEVER ATTEMPTED — recorded
    # so the gap is visible and countable, rather than showing up as a failed
    # send or, worse, as a policy violation.
    skipped_window = "skipped_window"
    # Opted out via STOP. Also never attempted.
    skipped_opted_out = "skipped_opted_out"
    failed = "failed"


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # The idempotency mechanism, not an index for speed. See the module
        # docstring: the insert failing IS the duplicate-suppression.
        UniqueConstraint("event_key", name="uq_notification_event_key"),
        Index(
            "ix_notifications_pending",
            "status",
            "id",
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("ix_notifications_order", "order_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # What caused this message, as a stable string: "ND072622:order_preparing".
    # Derived from the order and the transition rather than random, so the same
    # transition can never produce two rows even across processes or retries.
    event_key: Mapped[str] = mapped_column(String(80))

    diner_wa_id: Mapped[str] = mapped_column(String(32), index=True)
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
    order_code: Mapped[str] = mapped_column(String(16))

    kind: Mapped[NotificationKind] = mapped_column(
        Enum(NotificationKind, name="notification_kind", native_enum=False)
    )
    # The exact text to send, rendered when the row is written rather than at
    # send time. A message about someone's food and money is a receipt, and §24
    # settled that receipts are templated, never model-generated — rendering
    # early also means the log shows precisely what was sent.
    body: Mapped[str] = mapped_column(Text)

    status: Mapped[NotificationStatus] = mapped_column(
        Enum(NotificationStatus, name="notification_status", native_enum=False),
        default=NotificationStatus.pending,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))
    # WhatsApp's `wamid` for the sent message, so an outbound message can be
    # traced to a delivery report later.
    provider_message_id: Mapped[str | None] = mapped_column(String(200))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @staticmethod
    def key_for(order_code: str, kind: NotificationKind) -> str:
        """The stable dedup key for one transition of one order."""
        return f"{order_code}:{kind.value}"
