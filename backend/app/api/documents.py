"""KYC documents: staging one, listing them, reading one, verifying one.

⚠️ EVERY ROUTE HERE IS SUPERADMIN-ONLY AND THAT IS NOT NEGOTIABLE. These objects
are incorporation certificates and business PAN cards. `app/core/admin.py`
mounts this router behind `require_superadmin` at the ROUTER level, and
`tests/api/test_route_authz.py` walks the assembled app to prove no route under
`/api/admin` escaped it.

⚠️ AND THERE IS NO ROUTE THAT RETURNS A DOCUMENT'S BYTES. Reading one means
asking for a pre-signed URL that lives five minutes and is bound to the origin
rather than the CDN. A streaming endpoint would have been easier and would have
put a permanent, guessable, cacheable address on somebody's identity document.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import SuperAdmin
from app.core.audit import record
from app.core.db import as_utc, get_session
from app.core.storage import (
    DocumentStorageUnavailable,
    document_url,
    documents_configured,
    upload_document,
)
from app.kyc import staging
from app.models import DocumentKind, RestaurantDocument, User

log = logging.getLogger("nokvo.kyc")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/admin", tags=["kyc"])


class StagedOut(BaseModel):
    """What the rep's browser holds until the restaurant is created."""

    handle: str
    kind: DocumentKind
    filename: str | None
    size_bytes: int
    content_type: str


class DocumentOut(BaseModel):
    id: int
    kind: DocumentKind
    filename: str | None
    content_type: str
    size_bytes: int
    uploaded_at: datetime
    uploaded_by: str | None = None
    verified_at: datetime | None = None
    verified_by: str | None = None
    rejected_reason: str | None = None


class LinkOut(BaseModel):
    url: str
    expires_in_seconds: int


class VerifyIn(BaseModel):
    verified: bool = True
    #: Why it was rejected. Shown to whoever re-uploads, so the second attempt
    #: is not the same mistake.
    reason: str | None = None


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Document storage is not configured, so KYC documents cannot be "
        "handled. Set SPACES_KEY, SPACES_SECRET, SPACES_BUCKET and "
        "SPACES_REGION.",
    )


@router.post("/documents/stage", response_model=StagedOut)
async def stage(
    actor: SuperAdmin,
    kind: Annotated[DocumentKind, Form()],
    file: Annotated[UploadFile, File()],
) -> StagedOut:
    """Store a document now, attach it to a restaurant later.

    ⚠️ THE BYTES GO TO THEIR FINAL PRIVATE HOME IMMEDIATELY. There is no
    temporary bucket and no "unsafe" prefix that something later has to promote
    out of — a business PAN is exactly as sensitive before the restaurant exists
    as after. What is provisional is the DATABASE ROW, not the object.
    """
    if not documents_configured():
        raise _unavailable()

    try:
        blob_name, content_type, size = await upload_document(file, "pending")
    except DocumentStorageUnavailable:
        raise _unavailable() from None

    log.info("kyc: staged a %s (%s bytes) by admin:%s", kind.value, size, actor.id)
    return StagedOut(
        handle=staging.mint(
            kind=kind,
            blob_name=blob_name,
            content_type=content_type,
            size_bytes=size,
            uploaded_by=actor.id,
        ),
        kind=kind,
        filename=file.filename,
        size_bytes=size,
        content_type=content_type,
    )


async def _named(db: AsyncSession, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    user = await db.get(User, user_id)
    return user.name if user else None


async def _out(db: AsyncSession, row: RestaurantDocument) -> DocumentOut:
    return DocumentOut(
        id=row.id,
        kind=row.kind,
        filename=row.original_filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        uploaded_at=as_utc(row.uploaded_at),
        uploaded_by=await _named(db, row.uploaded_by_user_id),
        verified_at=as_utc(row.verified_at),
        verified_by=await _named(db, row.verified_by_user_id),
        rejected_reason=row.rejected_reason,
    )


@router.get(
    "/restaurants/{restaurant_id}/documents", response_model=list[DocumentOut]
)
async def documents(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> list[DocumentOut]:
    rows = (
        (
            await db.execute(
                select(RestaurantDocument)
                .where(RestaurantDocument.restaurant_id == restaurant_id)
                .order_by(RestaurantDocument.kind)
            )
        )
        .scalars()
        .all()
    )
    return [await _out(db, row) for row in rows]


@router.get("/documents/{document_id}/link", response_model=LinkOut)
async def link(document_id: int, db: SessionDep, actor: SuperAdmin) -> LinkOut:
    """A short-lived URL for one reviewer to open one document.

    ⚠️ THE ACCESS IS LOGGED. Somebody looked at an identity document; that is a
    fact worth being able to reconstruct, and it costs one audit row.
    """
    row = await db.get(RestaurantDocument, document_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such document.")

    if not documents_configured():
        raise _unavailable()

    record(
        db,
        actor=actor,
        action="document.viewed",
        target_type="restaurant",
        target_id=row.restaurant_id,
        detail={"document_id": row.id, "kind": row.kind.value},
    )
    await db.commit()

    from app.core.storage import DOCUMENT_URL_TTL_SECONDS

    return LinkOut(
        url=await document_url(row.blob_name),
        expires_in_seconds=DOCUMENT_URL_TTL_SECONDS,
    )


@router.post("/documents/{document_id}/verify", response_model=DocumentOut)
async def verify(
    document_id: int, body: VerifyIn, db: SessionDep, actor: SuperAdmin
) -> DocumentOut:
    """Record that a human looked at this and decided.

    ⚠️ UPLOADED IS NOT VERIFIED, WHICH IS WHY THIS ROUTE EXISTS AT ALL. A file
    arriving proves somebody had a file. Whether it is the right document, for
    the right entity, and legible, is a judgement — and the whole value of
    collecting these is that a named person made it.
    """
    row = await db.get(RestaurantDocument, document_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such document.")

    if body.verified:
        row.verified_by_user_id = actor.id
        row.verified_at = datetime.now(UTC)
        row.rejected_reason = None
    else:
        if not (body.reason or "").strip():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Say why it was rejected — whoever re-uploads needs to know.",
            )
        # Cleared rather than left standing: a rejected document is NOT
        # verified, and leaving the old stamp would let a re-review look like an
        # approval that nobody gave.
        row.verified_by_user_id = None
        row.verified_at = None
        row.rejected_reason = body.reason.strip()[:300]

    record(
        db,
        actor=actor,
        action="document.verified" if body.verified else "document.rejected",
        target_type="restaurant",
        target_id=row.restaurant_id,
        detail={"document_id": row.id, "kind": row.kind.value},
    )
    await db.commit()
    await db.refresh(row)
    return await _out(db, row)
