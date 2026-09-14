"""Encrypted inbound work; identifiers remain for deduplication after erasure."""
from datetime import UTC, datetime

from sqlalchemy import DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class InboundMessage(Base):
    __tablename__ = "inbound_messages"
    __table_args__ = (Index("ix_inbound_partition", "partition", "id"),
                      Index("ix_inbound_status", "status", "available_at"),
                      # The voice tracker's whole query: one kind, one window.
                      Index("ix_inbound_kind", "kind", "created_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_message_id: Mapped[str] = mapped_column(String(200), unique=True)
    provider: Mapped[str] = mapped_column(String(32))
    partition: Mapped[str] = mapped_column(String(64))
    payload_encrypted: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))

    # ---------------------------------------------------- what the tracker reads
    #
    # ⚠️ THE PAYLOAD IS ERASED WHEN A ROW FINISHES, so anything worth counting
    # afterwards has to be a column. These three are METADATA, never content —
    # a provider message type, a duration, a timestamp — which is what lets them
    # outlive `payload_encrypted` without outliving the diner's privacy.
    #
    # `kind` is the provider's own `type` at enqueue: "audio", "text",
    # "interactive", "order". Without it a finished voice note is
    # indistinguishable from a finished typed one — a refusal leaves `error`
    # behind, but a SUCCESS leaves nothing at all, so the tracker could only
    # ever have counted failures.
    kind: Mapped[str | None] = mapped_column(String(24))
    # What Deepgram is billed for. `validate_audio` already measures it and used
    # to throw it away; it is the only number that makes voice spend visible,
    # and `app/core/limits.py` bounds the LLM bill and nothing else.
    audio_seconds: Mapped[float | None] = mapped_column(Float)
    # When the row reached a terminal state. `created_at` to here is queue LAG,
    # which is worth having for every kind and not only for voice: `drain_once`
    # walks partitions serially, so one slow transcription delays the next
    # message in every other conversation.
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
