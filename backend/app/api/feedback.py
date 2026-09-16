"""Restaurant feedback for the product team.

Tenant-scoped on write: a restaurant can only create feedback for itself.
Cross-tenant on read: UltraAdmin is the product inbox and triage surface.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.admin import require_ultraadmin
from app.core.audit import record
from app.core.db import as_utc, get_session
from app.core.tenancy import CurrentUser, RestaurantId
from app.models.feedback import FeedbackKind, FeedbackStatus, RestaurantFeedback
from app.models.user import User

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UltraAdmin = Annotated[User, Depends(require_ultraadmin)]


class FeedbackCreate(BaseModel):
    kind: FeedbackKind = FeedbackKind.feedback
    message: str = Field(min_length=8, max_length=4000)
    page_path: str | None = Field(default=None, max_length=240)


class FeedbackOut(BaseModel):
    id: int
    restaurant_id: int
    restaurant_name: str
    kind: FeedbackKind
    status: FeedbackStatus
    submitted_by: str
    message: str
    page_path: str | None
    admin_notes: str | None
    triaged_by: str | None
    triaged_at: datetime | None
    created_at: datetime
    updated_at: datetime


class FeedbackPage(BaseModel):
    feedback: list[FeedbackOut]
    total: int
    by_status: dict[str, int]


class FeedbackPatch(BaseModel):
    status: FeedbackStatus | None = None
    admin_notes: str | None = Field(default=None, max_length=4000)


router = APIRouter(prefix="/api/feedback", tags=["feedback"])

ultra_router = APIRouter(
    prefix="/api/ultra/feedback",
    tags=["ultra"],
    dependencies=[Depends(require_ultraadmin)],
)


def _out(row: RestaurantFeedback) -> FeedbackOut:
    return FeedbackOut(
        id=row.id,
        restaurant_id=row.restaurant_id,
        restaurant_name=row.restaurant.name if row.restaurant else "Unknown restaurant",
        kind=row.kind,
        status=row.status,
        submitted_by=row.submitted_by,
        message=row.message,
        page_path=row.page_path,
        admin_notes=row.admin_notes,
        triaged_by=row.triaged_by.name if row.triaged_by else None,
        triaged_at=as_utc(row.triaged_at),
        created_at=as_utc(row.created_at),
        updated_at=as_utc(row.updated_at),
    )


@router.post("", response_model=FeedbackOut, status_code=status.HTTP_201_CREATED)
async def create_feedback(
    body: FeedbackCreate,
    db: SessionDep,
    rid: RestaurantId,
    user: CurrentUser,
) -> FeedbackOut:
    message = body.message.strip()
    if len(message) < 8:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Please write a little more detail.",
        )

    page_path = body.page_path.strip() if body.page_path else None
    if page_path == "":
        page_path = None

    row = RestaurantFeedback(
        restaurant_id=rid,
        user_id=user.id,
        kind=body.kind,
        submitted_by=user.name,
        message=message,
        page_path=page_path,
    )
    db.add(row)
    await db.commit()

    created = (
        await db.execute(
            select(RestaurantFeedback)
            .where(RestaurantFeedback.id == row.id)
            .options(
                selectinload(RestaurantFeedback.restaurant),
                selectinload(RestaurantFeedback.triaged_by),
            )
        )
    ).scalar_one()
    return _out(created)


@ultra_router.get("", response_model=FeedbackPage)
async def list_feedback(
    db: SessionDep,
    feedback_status: Annotated[FeedbackStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FeedbackPage:
    rows_query = (
        select(RestaurantFeedback)
        .options(
            selectinload(RestaurantFeedback.restaurant),
            selectinload(RestaurantFeedback.triaged_by),
        )
        .order_by(RestaurantFeedback.created_at.desc())
    )
    if feedback_status is not None:
        rows_query = rows_query.where(RestaurantFeedback.status == feedback_status)

    rows = (await db.execute(rows_query.limit(limit).offset(offset))).scalars().all()

    counts = (
        await db.execute(
            select(
                RestaurantFeedback.status,
                func.count(RestaurantFeedback.id),
            ).group_by(
                RestaurantFeedback.status,
            )
        )
    ).all()
    by_status = {s.value if hasattr(s, "value") else str(s): n for s, n in counts}

    return FeedbackPage(
        feedback=[_out(row) for row in rows],
        total=sum(by_status.values()),
        by_status=by_status,
    )


@ultra_router.patch("/{feedback_id}", response_model=FeedbackOut)
async def update_feedback(
    feedback_id: int,
    body: FeedbackPatch,
    db: SessionDep,
    actor: UltraAdmin,
) -> FeedbackOut:
    row = (
        await db.execute(
            select(RestaurantFeedback)
            .where(RestaurantFeedback.id == feedback_id)
            .options(
                selectinload(RestaurantFeedback.restaurant),
                selectinload(RestaurantFeedback.triaged_by),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such feedback.")

    changed: dict[str, object] = {}
    fields = body.model_fields_set
    if "status" in fields and body.status is not None and row.status != body.status:
        changed["status"] = {"from": row.status.value, "to": body.status.value}
        row.status = body.status
        row.triaged_by_user_id = actor.id
        row.triaged_at = datetime.now(UTC)
    if "admin_notes" in fields:
        row.admin_notes = (body.admin_notes or "").strip() or None
        changed["admin_notes"] = bool(row.admin_notes)
        if row.triaged_by_user_id is None:
            row.triaged_by_user_id = actor.id
            row.triaged_at = datetime.now(UTC)

    if changed:
        record(
            db,
            actor=actor,
            action="feedback.updated",
            target_type="restaurant_feedback",
            target_id=row.id,
            detail=changed,
        )

    await db.commit()

    updated = (
        await db.execute(
            select(RestaurantFeedback)
            .where(RestaurantFeedback.id == feedback_id)
            .options(
                selectinload(RestaurantFeedback.restaurant),
                selectinload(RestaurantFeedback.triaged_by),
            )
        )
    ).scalar_one()
    return _out(updated)
