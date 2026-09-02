"""Holding a KYC document between "uploaded" and "there is a restaurant".

⚠️ THIS EXISTS BECAUSE THE REQUIREMENT IS CIRCULAR. Incorporation certificate
and business PAN are compulsory — no restaurant may be created without them — but
`restaurant_documents.restaurant_id` is NOT NULL, so a document cannot be stored
before the restaurant it belongs to exists. Something has to hold the file across
that gap.

Three designs were possible and two are worse:

  * **Multipart onboarding.** Atomic and conceptually clean, and it would have
    rewritten all 57 existing calls to `POST /restaurants/onboard` across four
    test files — tests about WhatsApp attachment, owner provisioning and audit
    logging, none of which are about documents. Churning them would have buried
    what they actually pin.
  * **A drafts table**, with a nullable `restaurant_id` and a sweeper for rows
    nobody finished. A nullable foreign key on the one table whose whole job is
    "this document belongs to that business" is the wrong shape, and it makes
    every later query ask a question it should not have to.
  * **A signed handle**, which is this. The bytes go to Spaces immediately, under
    their final private prefix. What comes back is a short-lived JWT naming the
    object, and `onboard` redeems it inside the same transaction that creates the
    restaurant. No new table, no nullable key, no sweeper — the only cost is a
    blob left behind by an abandoned onboarding, which is bounded and listable.

⚠️ THE HANDLE IS SIGNED, NOT JUST OPAQUE. Both endpoints are superadmin-only, so
the threat is small — but without a signature the blob name is a free-text field
on the create call, and a typo or a copied line would attach one restaurant's
incorporation certificate to another. The signature makes the handle mean
exactly "this staff member uploaded this object, of this type, at this size".

⚠️ AND IT CARRIES ITS OWN `aud`, so a session cookie cannot be presented as a
document handle or the reverse. Same rule `app/api/history.py` already sets.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import settings
from app.models import DocumentKind

#: Distinguishes this from a session token. A JWT signed with the same key is
#: otherwise interchangeable with any other JWT signed with that key.
AUDIENCE = "nokvo.kyc.staged"

#: Long enough for a rep to upload three documents and finish the Embedded
#: Signup with the owner; short enough that a handle copied out of a network log
#: is worthless by the time anybody reads it.
TTL = timedelta(hours=2)


class BadHandle(ValueError):
    """The handle is missing, malformed, expired, or not one of ours."""


def mint(
    *,
    kind: DocumentKind,
    blob_name: str,
    content_type: str,
    size_bytes: int,
    uploaded_by: int,
) -> str:
    """A handle naming one staged object."""
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + TTL,
            "kind": kind.value,
            "blob": blob_name,
            "ct": content_type,
            "size": size_bytes,
            "by": uploaded_by,
        },
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )


def read(handle: str) -> dict:
    """Open a handle, or refuse it.

    Raises `BadHandle` rather than returning None: every caller of this must act
    on the failure, and a None that reads as "no documents" would turn a bad
    handle into a restaurant created without KYC — the exact outcome the whole
    gate exists to prevent.
    """
    try:
        payload = jwt.decode(
            handle,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
            audience=AUDIENCE,
        )
    except jwt.ExpiredSignatureError as exc:
        raise BadHandle(
            "That upload has expired. Upload the document again."
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise BadHandle("That upload reference is not valid.") from exc

    try:
        kind = DocumentKind(payload["kind"])
    except (KeyError, ValueError) as exc:
        raise BadHandle("That upload reference names no document type.") from exc

    if not payload.get("blob"):
        raise BadHandle("That upload reference names no file.")

    return {
        "kind": kind,
        "blob_name": payload["blob"],
        "content_type": payload.get("ct", "application/octet-stream"),
        "size_bytes": int(payload.get("size", 0)),
        "uploaded_by": payload.get("by"),
    }
