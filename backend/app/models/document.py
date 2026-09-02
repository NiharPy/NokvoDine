"""Proof that a restaurant is a real business.

⚠️ THESE ARE NOT MENU PHOTOS AND MUST NEVER BE STORED LIKE THEM.
`app/core/storage.py` is public-read on purpose — its docstring explains why, and
the reason is sound: WhatsApp's Cloud API fetches media BY URL, unauthenticated,
so a private object is one Meta cannot render. That reasoning covers photographs
of food. It does not cover a business PAN card.

A document here goes to a PRIVATE prefix and is read only through a short-lived
pre-signed URL issued to a superadmin. Reusing `upload_image` would have done two
separate irreversible things: run a PDF through `_to_jpeg` and destroy it, and
publish somebody's incorporation certificate to anyone who guessed a UUID.

⚠️ UPLOADED IS NOT VERIFIED. A file arriving proves somebody had a file. Whether
it is the right document, for the right entity, and legible, is a judgement a
person makes — so `verified_by_user_id` is separate from `uploaded_by_user_id`
and starts null. Treating an upload as verification would make the whole control
theatre: the point of collecting these is that a human looked.
"""

from __future__ import annotations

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

from app.core.db import Base


class DocumentKind(str, enum.Enum):
    """What a file is meant to prove."""

    #: Certificate of incorporation. COMPULSORY.
    incorporation = "incorporation"
    #: Business PAN. COMPULSORY.
    business_pan = "business_pan"
    #: GSTIN registration certificate. OPTIONAL — §65 already treats a missing
    #: GSTIN as "issue receipts, not tax invoices", so a restaurant without one
    #: is a supported case rather than an incomplete one.
    gstin = "gstin"


#: Without both of these there is no restaurant. Named once, here, so the
#: onboarding gate and the UltraAdmin panel cannot disagree about what
#: "compulsory" means.
REQUIRED_KINDS = (DocumentKind.incorporation, DocumentKind.business_pan)


class RestaurantDocument(Base):
    """One stored file, and who vouched for it."""

    __tablename__ = "restaurant_documents"

    __table_args__ = (
        # ⚠️ ONE LIVE DOCUMENT PER KIND. Two incorporation certificates for one
        # restaurant is not a richer record, it is an unanswerable question
        # about which one was checked. Replacing one deletes the old blob.
        UniqueConstraint("restaurant_id", "kind", name="uq_document_kind"),
        Index("ix_restaurant_documents_verified", "verified_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    kind: Mapped[DocumentKind] = mapped_column(
        Enum(DocumentKind, name="document_kind", native_enum=False), nullable=False
    )

    #: The object key inside the PRIVATE prefix. ⚠️ NOT A URL, and deliberately
    #: not one: there is no URL for this object that is valid for longer than a
    #: few minutes, and storing one would create a durable link to a document
    #: that is supposed to have none.
    blob_name: Mapped[str] = mapped_column(String(300))

    #: Kept so a download can be served with the right type. The file is stored
    #: byte-for-byte — no transcoding — so this is the truth about it.
    content_type: Mapped[str] = mapped_column(String(80))
    size_bytes: Mapped[int] = mapped_column(Integer)

    #: What the uploader called it. Shown to a reviewer as a hint, NEVER used to
    #: build `blob_name` — a user-supplied filename is a path-traversal and an
    #: overwrite-someone-else's-object vector, exactly as `upload_image` says.
    original_filename: Mapped[str | None] = mapped_column(String(255))

    uploaded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    # ⚠️ THE HUMAN JUDGEMENT, RECORDED AS ONE. Null until a person says the
    # document is what it claims to be. See the module docstring.
    verified_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Why a reviewer rejected it, if they did. Shown to whoever re-uploads, so
    #: the second attempt is not the same mistake.
    rejected_reason: Mapped[str | None] = mapped_column(String(300))

    @property
    def verified(self) -> bool:
        return self.verified_at is not None
