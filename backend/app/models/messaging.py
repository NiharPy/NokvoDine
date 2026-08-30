"""WhatsApp channel infrastructure: delivery idempotency and conversation memory.

Two tables that look unrelated but exist for the same reason — the demo kept
both in process memory, and both silently lose correctness the moment there is
more than one replica or a single restart.

`ProcessedMessage` replaces `webhook.py`'s `_seen` OrderedDict. That structure is
correctly written for one process (it locks, and it bounds its size) and is
useless across a restart or a second container: WhatsApp retries deliveries, so
the same "add 2 biryanis" would be applied twice. Deduplication has to be a
database uniqueness constraint, because check-then-act in application code has a
window between the check and the act that two replicas will land in.

`DinerSession` holds **conversation memory only** — what was last shown, last
added, last operated on. It is deliberately not cart state. The cart tables are
authoritative for what is in the cart; this is authoritative only for what the
diner was most recently talking about, which is what makes "make it one"
resolvable. Keeping them in separate tables means a stale session row can never
be mistaken for a stale cart.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONColumn


class MessageStatus(str, enum.Enum):
    """Where a delivery got to.

    `received` is written before any mutation and `processed` after, so a crash
    mid-handler leaves evidence: a row stuck at `received` means the message was
    claimed but its effect is unknown, which is exactly the case an operator
    needs to be able to find.
    """

    received = "received"
    processed = "processed"
    failed = "failed"
    ignored = "ignored"


def _now() -> datetime:
    return datetime.now(UTC)


class ProcessedMessage(Base):
    __tablename__ = "processed_messages"
    __table_args__ = (
        # The whole point of the table. Not an index for speed — the constraint
        # IS the deduplication mechanism, and the insert failing is the signal.
        UniqueConstraint("provider_message_id", name="uq_processed_provider_msg_id"),
        Index("ix_processed_messages_received_at", "received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # WhatsApp's `messages[].id` (`wamid.…`). Globally unique per Meta, so it is
    # not scoped by restaurant: the same id must never be processed twice even if
    # it somehow arrived addressed to two tenants.
    provider_message_id: Mapped[str] = mapped_column(String(200))

    # Nullable because a delivery can be rejected before the tenant is known —
    # an unknown phone_number_id still needs recording so retries stay deduped.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
    diner_wa_id: Mapped[str | None] = mapped_column(String(32), index=True)

    status: Mapped[MessageStatus] = mapped_column(
        Enum(MessageStatus, name="message_status", native_enum=False),
        default=MessageStatus.received,
        index=True,
    )
    # Set when a handler fails, so a failed delivery is diagnosable without logs.
    error: Mapped[str | None] = mapped_column(String(500))

    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DinerSession(Base):
    """Conversation memory. NOT cart state — see the module docstring."""

    __tablename__ = "diner_sessions"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id", "diner_wa_id", name="uq_diner_session_per_restaurant"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    diner_wa_id: Mapped[str] = mapped_column(String(32))

    # Free-form because the agent owns its own flow ("new", "await_confirm", …)
    # and this table should not have to change when that flow gains a step.
    stage: Mapped[str] = mapped_column(String(32), default="new")

    # Referent resolution reads these, in this order of preference. They point at
    # menu items rather than cart lines: a cart line can be deleted between two
    # messages, and a dangling id that still resolves is worse than no id.
    last_added_menu_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )
    last_referenced_menu_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )
    # What the diner was last shown, e.g. a list message's options. Plain JSON
    # list of ids, not FKs, because it is a transcript of what was displayed —
    # it should not change or fail when a menu item is later deleted.
    last_shown_menu_item_ids: Mapped[list] = mapped_column(JSONColumn, default=list)

    # The last cart operation applied, for "do that again" style follow-ups.
    last_operation: Mapped[str | None] = mapped_column(String(40))

    # An in-flight WhatsApp Flow: its single-use token and the map from form
    # slot to cart line. Both are needed to make sense of a submission, and
    # neither survives it.
    #
    # A column rather than a table because the lifetime is one exchange — a
    # table would be one that needs sweeping. JSON rather than a string because
    # the slot map is structured, and the first attempt at squeezing it into
    # `last_operation` (String(40)) failed on the wire, which is the right
    # place for that to fail but the wrong reason to have tried.
    pending_flow: Mapped[dict | None] = mapped_column(JSONColumn)

    # A courier's price, waiting to be accepted. Set only when a quote came
    # back HIGHER than the fee the cart showed, which is the one case worth
    # interrupting a diner for — see `app/chat/navigation.py:place`.
    #
    # It carries the address as well as the number, because the address may be
    # a transient one the diner asked us not to save (`id is None`) and there
    # would otherwise be nothing to re-resolve it from on the way back. Same
    # column-not-table reasoning as `pending_flow` above: one exchange.
    pending_quote: Mapped[dict | None] = mapped_column(JSONColumn)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
