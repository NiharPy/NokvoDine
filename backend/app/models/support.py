"""Customer support: a diner saying something went wrong, and who answers it.

WHERE A TICKET COMES FROM. The order tracker Flow (README §57) already carries
the order summary and, once it has arrived, a rating. Below both sits a support
box, and what a diner types into it lands here.

⚠️ SUPPORT IS NOT GATED ON DELIVERY, AND THE REVIEW IS. A rating collected while
food is still being cooked is a rating of the wait — but an order that never
turned up, a rider who cannot find the door, a missing item: those are exactly
the moments a diner needs to say something, and every one of them happens BEFORE
the order is complete. Gating support behind completion would mean the product
is silent for the whole period it is most needed, and the diner messages the
restaurant directly — which is the thing this replaces.

⚠️ AN UNANSWERED TICKET COSTS THE RESTAURANT VISIBILITY. `app/discovery/` reads
the overdue count and ranks a kitchen lower for it. That is the first
reputation signal in a sort that was previously distance and alphabet, so it is
bounded, reversible the moment a ticket is answered, and shown to the restaurant
in the console before it bites.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

#: How long a restaurant has to say something before a ticket counts as
#: overdue. A day, because a kitchen closes overnight and a rule that punished
#: them for sleeping would be a rule they could not satisfy.
#:
#: ONE DEFINITION, read by the overdue query, the console and the tests — the
#: shape `SELF_DELIVERY_FEE_CAP_PAISE` and `MIN_TOPUP_PAISE` established.
SLA_HOURS = 24

#: How long after delivery a diner may still report a problem.
#:
#: ⚠️ A DEADLINE, NOT AN OPENING. The window runs from the moment the tracker
#: Flow arrives — an order that never turned up is the one most worth
#: complaining about, and §57's argument for gating the RATING on delivery
#: inverts exactly here. This only closes it.
#:
#: Two hours is long enough to eat the food and notice what was wrong with it,
#: and short enough that a restaurant is not answering for a meal nobody can
#: remember. Without a deadline the ranking penalty would also have no horizon:
#: a complaint about a six-month-old order could move a kitchen down the page
#: today.
COMPLAINT_WINDOW_HOURS = 2

#: And for an order that was never delivered at all.
#:
#: ⚠️ MEASURED FROM PLACEMENT, BECAUSE THERE IS NO `cancelled_at` COLUMN.
#: `completed_at` is stamped on completion and nothing is stamped on
#: cancellation, so a window anchored to the cancellation cannot be computed
#: without a migration. A day from placement keeps it generously open through
#: the evening somebody's dinner was cancelled — which is precisely when they
#: want to say something — and still closes it, so a cancelled order from last
#: March is not a lever on this month's ranking.
CANCELLED_COMPLAINT_HOURS = 24

#: Where the ranking penalty steps. Under three overdue tickets a restaurant
#: takes the smaller one; at three it takes the larger.
#:
#: ⚠️ BOUNDED ON PURPOSE. The worst a restaurant can score is `2`, which sorts
#: it below equivalent kitchens and never removes it. A penalty that could grow
#: without limit would eventually be indistinguishable from being delisted, and
#: nobody would be able to tell whether a kitchen was ranked down or closed.
PENALTY_STEP = 3
MAX_PENALTY = 2


def _now() -> datetime:
    return datetime.now(UTC)


def overdue_before(*, now: datetime | None = None) -> datetime:
    """Tickets opened before this moment and still unanswered are overdue."""
    return (now or _now()) - timedelta(hours=SLA_HOURS)


class TicketStatus(str, enum.Enum):
    """Where a ticket got to.

    `answered` and `closed` are both "handled" and neither is overdue. They are
    kept apart because they are different sentences: answered means the diner
    was replied to, closed means the restaurant dealt with it some other way —
    a phone call, a refund, or a message that needed no reply. A restaurant
    without `closed` would have to invent a reply to clear a ticket, and an
    invented reply reaches a real diner.
    """

    open = "open"
    answered = "answered"
    closed = "closed"


#: Handled, however it happened. One definition, so "is this restaurant behind
#: on support" has one answer — the reasoning `COUNTED` and `LIVE_RUN` follow.
HANDLED: tuple[TicketStatus, ...] = (TicketStatus.answered, TicketStatus.closed)


class SupportTicket(Base):
    """One thing a diner said went wrong."""

    __tablename__ = "support_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    #: Always about an order — the Flow it is raised from is sent per order, so
    #: there is no path here that is not. CASCADE, because a ticket about an
    #: order that no longer exists describes nothing.
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )

    #: Who to reply to. Snapshotted rather than joined through the order for
    #: `delivery_runs.partner_phone`'s reason: this is the number a reply will
    #: be sent to, and it should not change because something else did.
    diner_wa_id: Mapped[str] = mapped_column(String(32), index=True)

    #: What they typed, verbatim. Never summarised or classified on the way in —
    #: the restaurant is the one who has to act on it, and a paraphrase is a
    #: worse version of the sentence they need to read.
    body: Mapped[str] = mapped_column(Text)

    status: Mapped[TicketStatus] = mapped_column(
        Enum(TicketStatus, name="ticket_status", native_enum=False),
        default=TicketStatus.open,
        index=True,
    )

    #: ⚠️ THIS IS WHAT THE PENALTY READS, and it is a timestamp rather than a
    #: flag so "how long did they take" stays answerable after an argument about
    #: it. Set once, by the first reply or close — a second reply does not move
    #: it, because response time is measured to the first answer.
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: What the restaurant said back. Null on a ticket they closed without
    #: replying, which is a real and different outcome.
    response: Mapped[str | None] = mapped_column(Text)
    responded_by: Mapped[str | None] = mapped_column(String(120))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    order = relationship("Order")

    def handled(self) -> bool:
        return self.status in HANDLED

    def overdue(self, *, now: datetime | None = None) -> bool:
        """Open for longer than the SLA.

        THE TZINFO COERCION IS NOT DEFENSIVE CLUTTER — Postgres returns an aware
        datetime for a `timestamptz` and SQLite a naive one, and comparing the
        two raises `TypeError`. `CourierAccount.circuit_open` learned this the
        hard way and every timestamp comparison since has carried the guard.
        """
        if self.handled():
            return False
        opened = self.created_at
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=UTC)
        return opened < overdue_before(now=now)
