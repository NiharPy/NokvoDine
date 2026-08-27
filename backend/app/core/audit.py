"""Recording a staff action, in the same transaction as the action.

ONE RULE, AND IT IS THE WHOLE MODULE: `record()` adds a row and never commits.
The caller's transaction is what makes it durable, so the change and the record
of the change land together or neither does. `OnboardingService._transition`
already works this way for connection events, and the reasoning is the same —
an audit row written in its own transaction can survive a rolled-back change,
which is worse than no audit at all because it is confidently wrong.

`changed_fields()` is here rather than in the route because "what actually
changed" is a question with a wrong answer that looks right: comparing the
request body to the row records fields the caller *sent*, not fields that
*moved*. A PATCH that sets cuisine to the value it already had is not a change,
and recording it as one makes the log noisier every time somebody saves a form
without editing it.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models.audit import AdminAuditEvent

log = logging.getLogger("nokvo.audit")


def record(
    db: AsyncSession,
    *,
    actor: User,
    action: str,
    target_type: str,
    target_id: int | None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Queue an audit row in the caller's transaction. Never commits."""
    db.add(
        AdminAuditEvent(
            actor_user_id=actor.id,
            actor_name=actor.name,
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=detail or None,
        )
    )
    # A second record, outside the database, so a dropped table or a rolled-back
    # transaction is not the only place this existed.
    log.info(
        "admin action %s on %s %s by %s (%s)",
        action, target_type, target_id, actor.name, actor.id,
    )


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """`{field: {"from": x, "to": y}}` for fields that genuinely moved.

    Values are stringified because `detail` is JSON and the columns it
    describes include `time` and `Decimal`, neither of which serialises. The
    audit trail wants a readable record of what happened, not a round-trippable
    one — nothing reads these back into the model.
    """
    moved: dict[str, Any] = {}
    for field, new in after.items():
        old = before.get(field)
        if old != new:
            moved[field] = {
                "from": None if old is None else str(old),
                "to": None if new is None else str(new),
            }
    return moved
