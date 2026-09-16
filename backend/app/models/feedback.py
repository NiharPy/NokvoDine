"""Restaurant product feedback sent to NOKVO staff.

This is deliberately separate from `SupportTicket`. A support ticket is a diner
saying something went wrong with an order, and it affects a restaurant's
discovery ranking until the restaurant handles it. These rows are the
restaurant speaking to NOKVO about the product itself: bugs, friction and
feature requests that staff triage in UltraAdmin.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class FeedbackKind(str, enum.Enum):
    feedback = "feedback"
    feature = "feature"


class FeedbackStatus(str, enum.Enum):
    new = "new"
    reviewing = "reviewing"
    planned = "planned"
    done = "done"
    closed = "closed"


class RestaurantFeedback(Base):
    """One product note from a restaurant owner."""

    __tablename__ = "restaurant_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    kind: Mapped[FeedbackKind] = mapped_column(
        Enum(FeedbackKind, name="feedback_kind", native_enum=False, length=20),
        default=FeedbackKind.feedback,
        index=True,
    )
    status: Mapped[FeedbackStatus] = mapped_column(
        Enum(FeedbackStatus, name="feedback_status", native_enum=False, length=20),
        default=FeedbackStatus.new,
        index=True,
    )

    #: Snapshotted so the row still reads well if the owner account is detached.
    submitted_by: Mapped[str] = mapped_column(String(120))
    message: Mapped[str] = mapped_column(Text)
    page_path: Mapped[str | None] = mapped_column(String(240))

    admin_notes: Mapped[str | None] = mapped_column(Text)
    triaged_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    triaged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    restaurant = relationship("Restaurant")
    user = relationship("User", foreign_keys=[user_id])
    triaged_by = relationship("User", foreign_keys=[triaged_by_user_id])

    __table_args__ = (
        Index("ix_restaurant_feedback_status_created", "status", "created_at"),
        Index(
            "ix_restaurant_feedback_restaurant_created",
            "restaurant_id",
            "created_at",
        ),
    )
