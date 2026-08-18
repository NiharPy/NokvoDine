"""Transactional outbox — how a state change becomes an event without a dual write.

An order is placed by writing Postgres. Publishing to Event Hubs is a
*consequence* of that write, never a precondition for it.

The alternative, publishing inline, is broken in both orderings: crash after the
INSERT and the event is lost forever; publish first and you have announced an
order that does not exist. It also makes order placement fail whenever the
broker is unreachable, and for a food business a lost order is a lost customer —
no messaging feature is worth that trade.

So a row lands here **in the same transaction as the order**, and a relay
publishes it afterwards. Event Hubs can be down for an hour with no customer
impact and no data loss: the rows simply queue.

That buys durability at the cost of exactly-once. Delivery is **at-least-once** —
a relay can publish and then crash before marking the row — so `id` travels in
the envelope as `event_id` and consumers dedupe on it. That mirrors what
`processed_messages.provider_message_id` already does for inbound WhatsApp
deliveries, so the same discipline holds at both edges of the system.
"""

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import CHAR, TypeDecorator

from app.core.db import Base, JSONColumn


class GUID(TypeDecorator):
    """UUID on Postgres, 36-char string elsewhere.

    Same reasoning as `JSONColumn`: the offline suite runs on SQLite and cannot
    see `postgresql.UUID`, and cart logic that can only be tested against a
    live Postgres would not get tested honestly.
    """

    impl = CHAR
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class OutboxStatus(str, enum.Enum):
    pending = "pending"
    published = "published"
    # Give-up state after repeated failures. Deliberately not deleted: an event
    # that could not be published is evidence, and silently dropping it would
    # make a gap in the stream invisible.
    failed = "failed"


def _now() -> datetime:
    return datetime.now(UTC)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        # The relay's hot query: oldest pending first. Partial on Postgres so the
        # index stays small as published rows accumulate.
        Index(
            "ix_outbox_pending",
            "status",
            "id",
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("ix_outbox_aggregate", "aggregate_type", "aggregate_id"),
    )

    # Surrogate integer key gives the relay a cheap total order to drain in.
    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Travels in the envelope as `event_id` and is what consumers dedupe on.
    # Generated here rather than by the database so the value is known before
    # the transaction commits.
    event_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), unique=True, default=uuid.uuid4
    )

    event_type: Mapped[str] = mapped_column(String(64), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)

    # Event Hubs preserves order within a partition, and the partition key is
    # this. Per-restaurant order is what a kitchen display needs; ordering
    # across restaurants is meaningless.
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )

    aggregate_type: Mapped[str] = mapped_column(String(32))
    aggregate_id: Mapped[str] = mapped_column(String(64))

    payload: Mapped[dict] = mapped_column(JSONColumn, default=dict)

    status: Mapped[OutboxStatus] = mapped_column(
        Enum(OutboxStatus, name="outbox_status", native_enum=False),
        default=OutboxStatus.pending,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def envelope(self) -> dict:
        """The wire format. Versioned so a schema change cannot silently break a consumer."""
        return {
            "event_id": str(self.event_id),
            "event_type": self.event_type,
            "schema_version": self.schema_version,
            "occurred_at": self.occurred_at.isoformat(),
            "restaurant_id": self.restaurant_id,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": self.aggregate_id,
            "payload": self.payload,
        }

    @property
    def partition_key(self) -> str:
        """Keyed by restaurant so one restaurant's events stay ordered."""
        return str(self.restaurant_id if self.restaurant_id is not None else "none")


class OrderEventLog(Base):
    """What the consumer projects. The read side of the stream.

    Deliberately a separate table from `outbox_events`: that one is the
    producer's queue and belongs to the writer, this one is a consumer's own
    materialised view and would in production live in a different service (and
    eventually a different database). Keeping them apart now means moving the
    consumer out later is a deployment change, not a rewrite.

    `event_id` is UNIQUE and that is the entire dedup mechanism. Delivery is
    at-least-once, so the same event WILL arrive twice sooner or later; the
    insert simply fails the second time.
    """

    __tablename__ = "order_event_log"
    __table_args__ = (
        Index("ix_order_event_log_order", "restaurant_id", "order_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(GUID(), unique=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    restaurant_id: Mapped[int | None] = mapped_column(Integer, index=True)
    order_code: Mapped[str] = mapped_column(String(64), index=True)

    # Denormalised for a kitchen feed: the point of a projection is to answer a
    # question without joining back to the writer's tables.
    status: Mapped[str | None] = mapped_column(String(32))
    total_paise: Mapped[int | None] = mapped_column(Integer)
    item_count: Mapped[int | None] = mapped_column(Integer)

    payload: Mapped[dict] = mapped_column(JSONColumn, default=dict)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
