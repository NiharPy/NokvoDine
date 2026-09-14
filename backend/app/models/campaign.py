"""A campaign, and the audience frozen at the moment it was paid for.

TWO TABLES, AND EACH ANSWERS ONE QUESTION — the shape `app/models/wallet.py`
uses, for the same reason:

    campaigns              what was composed, who it was aimed at, what it cost
    campaign_recipients    exactly who it went to, and what happened to each

⚠️ **THE AUDIENCE IS FROZEN WHEN PAYMENT STARTS, AND THAT IS WHAT IS CHARGED
FOR.** `audience.count()` moves — somebody opts out, a new diner ticks the box,
an order ages past a segment boundary. A campaign that priced off a live count
and then sent to a live count would charge one number and send another, and
nobody could say afterwards which was right. So the rows are written before the
payment page opens, and `recipients_quoted` is `COUNT(campaign_recipients)` by
construction.

⚠️ **AND THE FREEZE IS A PRICE, NOT A PERMISSION.** A diner who opts out
between payment and send is still SKIPPED — consent beats the snapshot, always,
and `sender.py` re-checks every recipient at send time. What is not spent
becomes credit, because the alternative is a refund rail for amounts that are
usually single-digit rupees.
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
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class CampaignStatus(str, enum.Enum):
    """Where a campaign is. The order is the lifecycle.

    ⚠️ `paid` AND `sending` ARE SEPARATE, and collapsing them would lose the
    one state an operator needs during an incident: money taken, nothing sent
    yet. That is recoverable — the loop simply has not reached it — and it must
    not look like a send that stalled halfway.
    """

    #: Composed, not yet priced. The only state that can still be edited.
    draft = "draft"
    #: Audience frozen, amount fixed, payment page available.
    awaiting_payment = "awaiting_payment"
    #: PayU confirmed it. Nothing has been sent.
    paid = "paid"
    #: The loop has started working through the recipients.
    sending = "sending"
    #: Every recipient reached a terminal state.
    sent = "sent"
    #: Abandoned before payment. Terminal, and costs nothing.
    cancelled = "cancelled"
    #: Paid for and then could not be sent at all — a template that was paused
    #: between payment and send, an account that went offline. The amount is
    #: credited; this state exists so somebody can see that it happened.
    failed = "failed"


#: Campaigns that must not be edited, re-priced or re-paid.
SETTLED: tuple[CampaignStatus, ...] = (
    CampaignStatus.paid,
    CampaignStatus.sending,
    CampaignStatus.sent,
    CampaignStatus.failed,
)


class RecipientStatus(str, enum.Enum):
    pending = "pending"
    #: CLAIMED by a worker and not yet resolved.
    #:
    #: ⚠️ **THE SECOND DEFENCE AGAINST A DOUBLE SEND, AND THE ONLY ONE THAT
    #: WORKS ON EVERY DIALECT.** `FOR UPDATE SKIP LOCKED` is the first, and it
    #: is a Postgres feature — SQLite omits it silently, so on any deployment
    #: or test that is not Postgres the lock is not there at all. A worker
    #: moves a row here with a conditional `UPDATE … WHERE status = 'pending'`
    #: and sends only if that touched a row, so two workers cannot both send to
    #: one diner even with no locking underneath. Same compare-and-swap
    #: `cart/idempotency.py:claim` uses inbound.
    #:
    #: A row still here when a campaign finishes is a worker that died holding
    #: it. `sender._finish` credits those rather than guessing — see there.
    sending = "sending"
    sent = "sent"
    #: Consent was withdrawn between the freeze and the send. Never attempted,
    #: and credited back. The count of these is the honest answer to "why did
    #: 412 people get this when I paid for 415".
    skipped_opted_out = "skipped_opted_out"
    #: Past `marketing_max_per_diner_per_week`. Never attempted, credited.
    skipped_capped = "skipped_capped"
    #: Meta refused it. Credited, because the restaurant got nothing.
    failed = "failed"


#: Recipients that cost the restaurant nothing and are credited back.
#:
#: ⚠️ `sending` IS NOT HERE because it is not terminal. `sender._finish` turns
#: an abandoned claim into `failed` first, so it is credited as a failure rather
#: than as a state of its own — the restaurant gets their money back for a
#: message nobody can prove was sent.
REFUNDABLE: tuple[RecipientStatus, ...] = (
    RecipientStatus.skipped_opted_out,
    RecipientStatus.skipped_capped,
    RecipientStatus.failed,
)


def _now() -> datetime:
    return datetime.now(UTC)


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        Index("ix_campaigns_restaurant", "restaurant_id", "id"),
        # The send loop's query: anything paid and not finished.
        Index("ix_campaigns_status", "status", "id"),
        # ⚠️ THE PAYMENT IDEMPOTENCY. PayU may deliver a webhook more than once
        # and the browser return may arrive alongside it; `txnid` is ours and
        # unique, so the row is found rather than a second one created.
        UniqueConstraint("txnid", name="uq_campaign_txnid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    status: Mapped[CampaignStatus] = mapped_column(
        Enum(CampaignStatus, name="campaign_status", native_enum=False),
        default=CampaignStatus.draft,
    )

    # ---------------------------------------------------------- what it says
    #: The key from `app/marketing/templates.py:SHAPES`. Not an enum, for the
    #: reason `MarketingTemplate.shape_key` gives.
    shape_key: Mapped[str] = mapped_column(String(32))
    #: The one line the owner wrote — `{{3}}` on every shape.
    message: Mapped[str] = mapped_column(Text)

    # ---------------------------------------------------------- who it is for
    segment: Mapped[str] = mapped_column(String(32), default="everyone")
    #: The segment's parameters, as given. Kept verbatim so a campaign can be
    #: explained a year later without re-deriving what "lapsed" meant that day.
    segment_params: Mapped[str | None] = mapped_column(String(300))
    #: The sentence the console showed the owner before they paid.
    segment_label: Mapped[str | None] = mapped_column(String(200))

    # ------------------------------------------------------------- the money
    #
    # ⚠️ THE PRICE IS SNAPSHOTTED, NOT READ FROM `settings` AT SEND TIME. The
    # rate card is a setting and settings change; a campaign paid at ₹1.50 must
    # report ₹1.50 forever, including in a credit calculated next month.
    recipients_quoted: Mapped[int] = mapped_column(Integer, default=0)
    price_paise_each: Mapped[int] = mapped_column(Integer, default=0)
    amount_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: Ours, and the key PayU echoes back. `mk<id>-<yymm>-<hex>`.
    txnid: Mapped[str | None] = mapped_column(String(32))
    gateway_payment_id: Mapped[str | None] = mapped_column(String(64))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: What was paid for and not spent — skipped or failed recipients, at the
    #: snapshotted price. Applied to this restaurant's next campaign.
    credited_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    #: Credit from EARLIER campaigns consumed by this one.
    credit_applied_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    # ------------------------------------------------------------- progress
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    recipients: Mapped[list["CampaignRecipient"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )

    @property
    def payable(self) -> bool:
        return self.status is CampaignStatus.awaiting_payment

    @property
    def editable(self) -> bool:
        return self.status is CampaignStatus.draft


class CampaignRecipient(Base):
    """One diner on one campaign. The frozen audience.

    ⚠️ UNIQUE ON `(campaign_id, wa_id)`, AND THE FAILING INSERT IS THE
    DEDUPLICATION — the mechanism `notifications.event_key` and
    `processed_messages` both use. A freeze that ran twice, or resumed after a
    crash, must not charge a diner's message twice or send it twice.
    """

    __tablename__ = "campaign_recipients"
    __table_args__ = (
        UniqueConstraint("campaign_id", "wa_id", name="uq_campaign_recipient"),
        # The send loop: this campaign's next unsent batch.
        Index("ix_campaign_recipients_pending", "campaign_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )

    wa_id: Mapped[str] = mapped_column(String(32))
    #: The name as it was at freeze time — `{{1}}`. Snapshotted rather than
    #: looked up at send time so the message a restaurant previewed is the
    #: message that goes, and so the send path needs no second query.
    name: Mapped[str] = mapped_column(String(60), default="there")

    status: Mapped[RecipientStatus] = mapped_column(
        Enum(RecipientStatus, name="campaign_recipient_status", native_enum=False),
        default=RecipientStatus.pending,
    )
    #: Meta's id for the message, which is how the delivery status webhook and
    #: `message_usage` later tie a charge back to this row.
    provider_message_id: Mapped[str | None] = mapped_column(String(200))
    error: Mapped[str | None] = mapped_column(String(300))

    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )

    campaign: Mapped["Campaign"] = relationship(back_populates="recipients")
