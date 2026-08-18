"""Blob storage for menu photos.

Routes never touch the Azure SDK directly — they go through `upload_image` and
`delete_blob`, so swapping backends later is one module.

The container is public-read by design: WhatsApp's Cloud API fetches media *by
URL*, and a SAS link would expire and silently break images in diner
conversations. Menu photos are meant to be seen, so there is nothing to protect.
That does mean anything written here is world-readable — never put anything but
a processed menu image in this container.
"""

import io
import uuid

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobServiceClient
from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

from app.core.config import settings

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


async def _read_capped(upload: UploadFile) -> bytes:
    """Read the upload, aborting once it exceeds the cap.

    Chunked deliberately: `await upload.read()` would pull an arbitrarily large
    body into memory *before* any size check could reject it.
    """
    buffer = bytearray()
    while chunk := await upload.read(CHUNK):
        buffer.extend(chunk)
        if len(buffer) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"Image must be under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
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


async def upload_image(upload: UploadFile, prefix: str) -> tuple[str, str]:
    """Store a processed image. Returns (public_url, blob_name)."""
    raw = await _read_capped(upload)
    if not raw:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Empty upload.")

    jpeg = _to_jpeg(raw)

    # Random name: a user-supplied filename is a path-traversal and
    # overwrite-someone-else's-image vector.
    blob_name = f"{prefix}/{uuid.uuid4().hex}.jpg"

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

    return url, blob_name


async def delete_blob(blob_name: str) -> None:
    """Best-effort delete. An already-missing blob is success, not an error."""
    service = _client()
    async with service:
        container = service.get_container_client(settings.blob_container)
        try:
            await container.delete_blob(blob_name)
        except ResourceNotFoundError:
            pass
