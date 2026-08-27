"""Append-only record of what NOKVO staff did.

WHY A SECOND AUDIT TABLE. `whatsapp_account_events` already records every
connection transition, and it stays the source of truth for those — duplicating
the state machine here would create two records that will eventually disagree.
What it does not cover is everything else a superadmin can do: creating a
restaurant, editing one, and later provisioning an owner. Those are
cross-tenant, privileged and mutating, and today they leave no trace at all.

A staff surface that can reach every tenant without a trail is not defensible.
Not because staff are suspected, but because "what happened to this restaurant's
settings last Tuesday" has to have an answer that is not somebody's memory.

WRITES ONLY. Opening a restaurant is not recorded. That keeps the table small
enough to actually read during an incident, and staff have no route to a
tenant's orders or diner data — the moment one exists, read logging should land
with it.

NEVER UPDATED, NEVER DELETED. Same discipline as `whatsapp_account_events` and
`order_event_log`.
"""

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONColumn


def _now() -> datetime:
    return datetime.now(UTC)


class AdminAuditEvent(Base):
    __tablename__ = "admin_audit_log"
    __table_args__ = (
        Index("ix_admin_audit_target", "target_type", "target_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # SET NULL rather than CASCADE: deleting an account must not delete the
    # record of what it did. That is the whole point of the table.
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    # DENORMALISED ON PURPOSE, and it is the reason the FK above can be
    # nullable without loss. When an account is deleted the id goes to NULL and
    # an audit row that has forgotten who acted is not an audit row. Same
    # reasoning that made `WhatsAppAccountEvent.actor` a free string.
    actor_name: Mapped[str] = mapped_column(String(32))

    # "restaurant.created", "restaurant.updated", "user.created". A free string
    # rather than an enum — this table must never fail to record something
    # because the action was not anticipated.
    action: Mapped[str] = mapped_column(String(48))

    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[int | None] = mapped_column(Integer)

    # For an update: {field: {"from": ..., "to": ...}}, and ONLY the fields that
    # actually changed. Never a credential, a token, or a one-time code.
    detail: Mapped[dict | None] = mapped_column(JSONColumn)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
