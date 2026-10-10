"""Blob storage for menu photos.

Routes never touch the Azure SDK directly — they go through `upload_image` and
`delete_blob`, so swapping backends later is one module.

⚠️ THAT SEAM HAS NOW BEEN SPENT, AND BOTH BACKENDS ARE LIVE AT ONCE. Spaces is
used when `SPACES_*` is configured and Azure otherwise, so a deployment can move
its images one step at a time rather than in a flag day — the old Azure URLs in
`menu_items.image_url` keep resolving while new uploads land in Spaces. Delete
the Azure branch once no row references it.

The container is public-read by design: WhatsApp's Cloud API fetches media *by
URL*, and a SAS link would expire and silently break images in diner
conversations. Menu photos are meant to be seen, so there is nothing to protect.
That does mean anything written here is world-readable — never put anything but
a processed menu image in this container.
"""

import base64
import io
import logging
import uuid
from typing import NamedTuple

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobServiceClient
from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

from app.core.config import settings

log = logging.getLogger("nokvo.storage")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_EDGE_PX = 1000
# Quality for stored dish photos. JPEG, because WhatsApp cannot deliver WebP.
JPEG_QUALITY = 85
CHUNK = 64 * 1024

# A 2 KB file can decode to gigabytes. Pillow warns above its own default; this
# makes it a hard refusal well below anything a real photo needs.
Image.MAX_IMAGE_PIXELS = 50_000_000


def _client() -> BlobServiceClient:
    if not settings.azure_storage_connection_string:
        # Fail here with something readable rather than deep inside the SDK.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Image storage is not configured (AZURE_STORAGE_CONNECTION_STRING).",
        )
    return BlobServiceClient.from_connection_string(
        settings.azure_storage_connection_string
    )


async def _read_capped(
    upload: UploadFile,
    *,
    limit: int = MAX_UPLOAD_BYTES,
    what: str = "Image",
) -> bytes:
    """Read the upload, aborting once it exceeds the cap.

    Chunked deliberately: `await upload.read()` would pull an arbitrarily large
    body into memory *before* any size check could reject it.

    ⚠️ THE CAP IS A PARAMETER BECAUSE THERE ARE NOW TWO OF THEM, AND THEY ARE
    NOT INTERCHANGEABLE. 5 MB is sized for a menu photograph; a scanned
    certificate from a phone is routinely larger. Reading the document path
    against the image cap would reject legitimate uploads, and reading the image
    path against the document cap would let a 15 MB image into `_to_jpeg`.
    """
    buffer = bytearray()
    while chunk := await upload.read(CHUNK):
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"{what} must be under {limit // (1024 * 1024)} MB.",
            )
    return bytes(buffer)


def _to_jpeg(raw: bytes) -> bytes:
    """Decode, downscale, re-encode as JPEG.

    JPEG and not WebP, which this used to produce. WebP is the better web
    format and it is unusable here: the WhatsApp Cloud API *accepts* a webp
    link at send time and then fails to deliver the message
    (DELIVERY STATUS: FAILED, observed on a real send). Only JPEG and PNG
    render. WhatsApp is the product's primary surface, so it decides the
    format, and the console renders JPEG perfectly well.

    Decoding is the actual file-type check — the client's declared content-type
    is trivially forged, so it is never trusted. Re-encoding also strips EXIF,
    which on a phone photo routinely carries the GPS location of the kitchen.
    """
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()  # structural check; consumes the image
        with Image.open(io.BytesIO(raw)) as image:
            # Flatten alpha onto white: a transparent PNG otherwise turns into
            # a black box on a light menu card.
            if image.mode in ("RGBA", "LA", "P"):
                image = image.convert("RGBA")
                flat = Image.new("RGB", image.size, (255, 255, 255))
                flat.paste(image, mask=image.split()[-1])
                image = flat
            else:
                image = image.convert("RGB")

            image.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX), Image.Resampling.LANCZOS)

            out = io.BytesIO()
            # `optimize` and `progressive` cost a little CPU once and save
            # bytes on every fetch, including Meta's.
            image.save(
                out, format="JPEG", quality=JPEG_QUALITY,
                optimize=True, progressive=True,
            )
            return out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "That file isn't a readable image (JPEG, PNG or WebP).",
        ) from exc


#: The longest edge of a dish thumbnail for a WhatsApp Flow picker, in pixels.
#:
#: ⚠️ **SMALL BECAUSE META'S CAP IS ON BYTES, NOT PIXELS.** A list component's
#: image may not exceed 100KB (Flow JSON 6.0 reduced it from 300KB), and it
#: travels as inline base64 — which is 4 bytes for every 3 — so the JPEG itself
#: has to come in under about 74KB. 320px at quality 70 lands well inside that
#: for a photograph of a plate, and `thumbnail_b64` steps the quality down
#: until it fits rather than trusting one guess.
THUMB_EDGE_PX = 320

#: Where the stepping starts, and where it is allowed to stop.
THUMB_QUALITY = 70
THUMB_MIN_QUALITY = 35

#: Meta's hard limit on a list component's image, in bytes of BASE64 — which is
#: what actually travels. Checked against the encoded string rather than the
#: JPEG, because the encoded string is what Meta measures.
THUMB_MAX_B64_BYTES = 100 * 1024


def thumbnail_b64(raw: bytes) -> str | None:
    """A dish photo small enough to ride inside a Flow picker option.

    ⚠️ **PRECOMPUTED AND STORED, NEVER BUILT ON DEMAND.** The Flows endpoint has
    a 10-second timeout, and a menu screen shows a dozen dishes — fetching and
    re-encoding a dozen photographs inside that budget is not a thing to rely on
    once, let alone on every screen exchange. `menu_items.image_thumb_b64` holds
    the answer from the moment the photo is uploaded.

    ⚠️ **AND IT STEPS THE QUALITY DOWN UNTIL IT FITS.** 100KB is a hard refusal
    from Meta, and a dark photograph of a thali compresses far worse than a plate
    on white — a single fixed quality would pass for most dishes and fail for the
    ones a restaurant is proudest of. Returning None rather than an oversized
    string is deliberate: a menu row without a picture still sells food, and a
    Flow that Meta refuses sells none.

    Returns the bare base64, no `data:` prefix — the picker's `image` property
    wants the payload alone.
    """
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.mode in ("RGBA", "LA", "P"):
                image = image.convert("RGBA")
                flat = Image.new("RGB", image.size, (255, 255, 255))
                flat.paste(image, mask=image.split()[-1])
                image = flat
            else:
                image = image.convert("RGB")
            image.thumbnail(
                (THUMB_EDGE_PX, THUMB_EDGE_PX), Image.Resampling.LANCZOS
            )

            for quality in range(THUMB_QUALITY, THUMB_MIN_QUALITY - 1, -10):
                out = io.BytesIO()
                image.save(
                    out, format="JPEG", quality=quality, optimize=True
                )
                encoded = base64.b64encode(out.getvalue()).decode()
                if len(encoded) <= THUMB_MAX_B64_BYTES:
                    return encoded
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        # ⚠️ NO RAISE. This runs alongside an upload that has ALREADY succeeded
        # its own `_to_jpeg` check, so a failure here is not the diner's or the
        # owner's fault and must not fail their upload — it costs a thumbnail,
        # not a menu photograph.
        log.exception("could not build a flow thumbnail")
        return None
    log.warning("no flow thumbnail fits 100KB even at quality %s", THUMB_MIN_QUALITY)
    return None


#: Cached hard, because the name is a random uuid and therefore immutable —
#: the same bytes can never appear under it twice.
CACHE_CONTROL = "public, max-age=31536000, immutable"


def _spaces_configured() -> bool:
    return bool(
        settings.spaces_key and settings.spaces_secret and settings.spaces_bucket
    )


def _spaces():
    """An S3 client pointed at DigitalOcean Spaces.

    ⚠️ THE MODULE DOCSTRING PROMISED THIS SEAM — "swapping backends later is one
    module" — and this is it being spent. Spaces speaks S3, so the change is a
    client and an endpoint rather than a rewrite of everything that stores a
    picture.
    """
    import aioboto3

    session = aioboto3.Session()
    return session.client(
        "s3",
        region_name=settings.spaces_region,
        endpoint_url=f"https://{settings.spaces_region}.digitaloceanspaces.com",
        aws_access_key_id=settings.spaces_key,
        aws_secret_access_key=settings.spaces_secret,
    )


def _public_url(blob_name: str) -> str:
    """Where a browser fetches this image from.

    The CDN hostname when one is configured, the origin bucket otherwise. They
    are different hostnames and it is the CDN one that belongs in a URL a diner
    loads — the origin serves it too, just without the edge or the cache.
    """
    if settings.spaces_cdn_host:
        return f"https://{settings.spaces_cdn_host}/{blob_name}"
    return (
        f"https://{settings.spaces_bucket}."
        f"{settings.spaces_region}.digitaloceanspaces.com/{blob_name}"
    )


def public_url(blob_name: str) -> str:
    """The URL a public-read object is served from.

    ⚠️ ONLY EVER FOR OBJECTS WRITTEN WITH `ACL="public-read"`. Everything under
    the document prefix is deliberately written without an ACL and is private —
    handing one of those out through here would produce a link that 403s, or
    worse, one that does not. `document_url` is the signed path for those.
    """
    return _public_url(blob_name)


def blob_in(url: str | None) -> str | None:
    """The blob name inside one of OUR image URLs, or None.

    ⚠️ **SO A REPLACED PHOTO CAN BE DELETED WITHOUT A SECOND COLUMN.**
    `menu_items` keeps `image_blob` beside `image_url` and deletes from that;
    `restaurants.cover_image_url` has no such column and `gallery_image_urls` is
    a JSON list of strings that `/dine` reads directly — adding a parallel list
    of blob names would mean two arrays that must stay in step, which is the
    failure this codebase warns about elsewhere. `_public_url` is deterministic,
    so the name can simply be read back out.

    ⚠️ **AND IT RETURNS None FOR ANYTHING IT DOES NOT RECOGNISE, WHICH IS THE
    POINT.** This module's own docstring records that older `menu_items.image_url`
    values still resolve against Azure while new uploads land in Spaces, so a URL
    here may well not be ours to delete. Matching only the prefixes this
    deployment currently writes means the caller deletes what it is certain
    about and leaves everything else alone — a leaked blob is bounded and
    listable; deleting a stranger's object is not recoverable.
    """
    if not url:
        return None
    prefixes = []
    if settings.spaces_cdn_host:
        prefixes.append(f"https://{settings.spaces_cdn_host}/")
    if settings.spaces_bucket and settings.spaces_region:
        prefixes.append(
            f"https://{settings.spaces_bucket}."
            f"{settings.spaces_region}.digitaloceanspaces.com/"
        )
    for prefix in prefixes:
        if url.startswith(prefix):
            name = url[len(prefix) :].split("?", 1)[0]
            # A prefix with nothing after it is not a blob, and `delete_blob("")`
            # is a request nobody meant to make.
            return name or None
    return None


class StoredImage(NamedTuple):
    """What storing one image produced.

    ⚠️ **A NAMED TUPLE RATHER THAN A WIDER TUPLE**, because §191 added a third
    value and `url, blob = await upload_image(...)` at two call sites would have
    kept unpacking cleanly right up until it did not. Attributes make the new
    one visible at the call site instead of silently shifting positions.
    """

    url: str
    blob: str
    #: A ≤100KB base64 JPEG for a WhatsApp Flow picker, or None — see
    #: `thumbnail_b64`. Built from the PROCESSED jpeg rather than the raw
    #: upload, so it inherits the alpha flattening and the EXIF stripping
    #: `_to_jpeg` already did and costs one decode instead of two.
    thumb_b64: str | None


async def upload_image(upload: UploadFile, prefix: str) -> StoredImage:
    """Store a processed image, and a thumbnail for a Flow picker."""
    raw = await _read_capped(upload)
    if not raw:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Empty upload.")

    jpeg = _to_jpeg(raw)
    # From the PROCESSED bytes, so the thumbnail inherits the alpha flattening
    # and EXIF stripping `_to_jpeg` just did. Built before either upload path
    # below, because both of them return.
    thumb = thumbnail_b64(jpeg)

    # Random name: a user-supplied filename is a path-traversal and
    # overwrite-someone-else's-image vector.
    blob_name = f"{prefix}/{uuid.uuid4().hex}.jpg"

    if _spaces_configured():
        async with _spaces() as client:
            await client.put_object(
                Bucket=settings.spaces_bucket,
                Key=blob_name,
                Body=jpeg,
                ContentType="image/jpeg",
                CacheControl=CACHE_CONTROL,
                # ⚠️ PUBLIC-READ, FOR THE REASON AT THE TOP OF THIS MODULE:
                # WhatsApp's Cloud API fetches media BY URL, unauthenticated, so
                # a private object is one Meta cannot render. Nothing sensitive
                # is stored here — only processed menu photographs.
                ACL="public-read",
            )
        return StoredImage(_public_url(blob_name), blob_name, thumb)

    service = _client()
    async with service:
        container = service.get_container_client(settings.blob_container)
        await container.upload_blob(
            name=blob_name,
            data=jpeg,
            overwrite=True,
            content_settings=ContentSettings(
                content_type="image/jpeg",
                # Immutable name, so it can be cached hard.
                cache_control="public, max-age=31536000, immutable",
            ),
        )
        url = f"{service.primary_endpoint.rstrip('/')}/{settings.blob_container}/{blob_name}"

    return StoredImage(url, blob_name, thumb)


async def delete_blob(blob_name: str) -> None:
    """Best-effort delete. An already-missing blob is success, not an error."""
    if _spaces_configured():
        async with _spaces() as client:
            # S3 `delete_object` is already idempotent — deleting a key that is
            # not there succeeds — so there is no equivalent of the
            # `ResourceNotFoundError` swallow below.
            await client.delete_object(
                Bucket=settings.spaces_bucket, Key=blob_name
            )
        return

    service = _client()
    async with service:
        container = service.get_container_client(settings.blob_container)
        try:
            await container.delete_blob(blob_name)
        except ResourceNotFoundError:
            pass


# --------------------------------------------------------------------- private
#
# ⚠️ EVERYTHING BELOW THIS LINE IS DELIBERATELY NOT LIKE EVERYTHING ABOVE IT.
# The image path is public-read because WhatsApp fetches media by URL,
# unauthenticated, and it transcodes to JPEG because a menu photo has no other
# job. A KYC document is the opposite on both counts, and reusing the image path
# for one would have done two irreversible things at once: destroyed a PDF in
# `_to_jpeg`, and published somebody's business PAN to anyone who guessed a UUID.

#: Documents are scans, and a phone camera makes bigger files than a menu photo
#: does. Still bounded — this is an upload endpoint reachable by staff.
MAX_DOCUMENT_BYTES = 15 * 1024 * 1024

#: What a certificate or a PAN card actually arrives as. No transcoding happens,
#: so this list is the whole defence against storing something unexpected.
DOCUMENT_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/heic": ".heic",
    "image/heif": ".heif",
}

#: ⚠️ A SEPARATE PREFIX, SO A MISTAKE IS VISIBLE RATHER THAN SILENT. Everything
#: under it is written without an ACL and is therefore private; a bucket policy
#: or lifecycle rule can be scoped to exactly this path.
DOCUMENT_PREFIX = "kyc"

#: How long a download link lives. Long enough for a reviewer to open it, short
#: enough that a URL pasted into a chat is dead before it is read.
DOCUMENT_URL_TTL_SECONDS = 300


class DocumentStorageUnavailable(RuntimeError):
    """Private storage is not configured, so nothing may be stored.

    ⚠️ THIS EXISTS TO PREVENT A FALLBACK, NOT TO REPORT ONE. `upload_image`
    falls back to Azure when `SPACES_*` is empty, and the Azure container is
    public-read for the same WhatsApp reason. A document path that inherited
    that behaviour would publish a PAN card the first time a setting was
    missing — a misconfiguration becoming a disclosure. So this refuses instead.
    """


def documents_configured() -> bool:
    """Whether a KYC document can be stored at all right now."""
    return _spaces_configured()


async def upload_document(upload: UploadFile, prefix: str) -> tuple[str, str, int]:
    """Store a document privately. Returns (blob_name, content_type, size).

    ⚠️ RETURNS NO URL, AND THAT IS THE DESIGN. There is no durable address for
    this object — `document_url` mints a short-lived one per reader. Handing
    back a URL here would invite it into a database column and turn "private"
    into "unlisted".
    """
    if not documents_configured():
        raise DocumentStorageUnavailable(
            "SPACES_KEY, SPACES_SECRET, SPACES_BUCKET and SPACES_REGION must be "
            "set before a KYC document can be stored. Refusing rather than "
            "falling back to public-read storage."
        )

    raw = await _read_capped(upload, limit=MAX_DOCUMENT_BYTES, what="Document")
    if not raw:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Empty upload.")

    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    suffix = DOCUMENT_TYPES.get(content_type)
    if suffix is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "A document must be a PDF or a photograph (JPEG, PNG or HEIC).",
        )

    # ⚠️ THE DECLARED TYPE IS CHECKED AGAINST THE BYTES. `content_type` is
    # supplied by whatever posted the form, so on its own it says nothing — a
    # `.exe` announced as `application/pdf` would otherwise be stored as one.
    if not _looks_like(raw, content_type):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "That file's contents do not match its type. Re-export it and try "
            "again.",
        )

    # Random name, same reason as `upload_image`: a user-supplied filename is a
    # path-traversal and an overwrite-somebody-else's-object vector.
    blob_name = f"{DOCUMENT_PREFIX}/{prefix}/{uuid.uuid4().hex}{suffix}"

    async with _spaces() as client:
        await client.put_object(
            Bucket=settings.spaces_bucket,
            Key=blob_name,
            Body=raw,
            ContentType=content_type,
            # ⚠️ NO ACL ARGUMENT AT ALL, WHICH IS HOW AN OBJECT STAYS PRIVATE.
            # Spaces defaults to private; `upload_image` has to ASK for
            # public-read. Passing nothing here is the safe direction, and
            # spelling that out is the point of this comment — a future edit
            # that "makes it consistent" with the image path above would be a
            # disclosure, not a tidy-up.
            #
            # Documents are never cached at an edge either: no CacheControl,
            # and `document_url` never returns a CDN hostname.
        )
    return blob_name, content_type, len(raw)


def _looks_like(raw: bytes, content_type: str) -> bool:
    """Whether the bytes match the type they claim to be.

    Magic numbers only — enough to catch a mislabelled or hostile upload, and
    deliberately not a full parse: this file is stored, never rendered by us.
    """
    if content_type == "application/pdf":
        return raw[:5] == b"%PDF-"
    if content_type == "image/jpeg":
        return raw[:3] == b"\xff\xd8\xff"
    if content_type == "image/png":
        return raw[:8] == b"\x89PNG\r\n\x1a\n"
    if content_type in ("image/heic", "image/heif"):
        # ISO base media: a `ftyp` box at offset 4, brand `heic`/`heix`/`mif1`.
        return raw[4:8] == b"ftyp"
    return False


async def document_url(blob_name: str) -> str:
    """A short-lived link one reviewer can open once.

    ⚠️ THE ORIGIN, NEVER THE CDN. `_public_url` prefers `spaces_cdn_host`
    because a menu photo should be served from an edge; a signed URL is bound to
    the origin host it was signed for, and an edge would also cache a response
    that is supposed to be per-reader and short-lived.
    """
    if not documents_configured():
        raise DocumentStorageUnavailable(
            "Private storage is not configured, so there is nothing to link to."
        )
    async with _spaces() as client:
        return await client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.spaces_bucket, "Key": blob_name},
            ExpiresIn=DOCUMENT_URL_TTL_SECONDS,
        )


async def head_bucket() -> None:
    """Prove the bucket exists and the credentials reach it.

    ⚠️ THE ONLY WAY TO ESTABLISH THIS. An unauthenticated GET on a Spaces bucket
    returns `404 NoSuchBucket` whether or not the bucket exists — verified
    against a name that cannot exist, which produced a byte-identical response.
    Existence is not observable without credentials, so anything that reasons
    about it from the outside is reasoning about nothing.
    """
    if not documents_configured():
        raise DocumentStorageUnavailable("SPACES_* is not configured.")
    async with _spaces() as client:
        await client.head_bucket(Bucket=settings.spaces_bucket)
