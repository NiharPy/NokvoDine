"""Stored dish photos must be a format WhatsApp can deliver.

This looks like a trivial assertion and it is not. `storage.py` originally
wrote WebP — the better web format, and the obvious choice for a console. The
WhatsApp Cloud API *accepts* a webp link at send time, returns a message id, and
then fails asynchronously: the only evidence is `DELIVERY STATUS: FAILED`
arriving on the webhook a few seconds later. Nothing raises, nothing logs an
error at the call site, and the diner simply never receives the photo.

Only JPEG and PNG render. WhatsApp is this product's primary surface, so it
decides the format.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.storage import _to_jpeg

# What Meta's Cloud API will actually deliver for a `type: image` message.
WHATSAPP_DELIVERABLE = {"JPEG", "PNG"}


def _sample(mode: str = "RGB", size: tuple[int, int] = (900, 700)) -> bytes:
    image = Image.new(mode, size, (150, 60, 30))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_uploads_are_encoded_in_a_format_whatsapp_can_deliver():
    with Image.open(io.BytesIO(_to_jpeg(_sample()))) as encoded:
        assert encoded.format in WHATSAPP_DELIVERABLE, (
            f"stored as {encoded.format}; WhatsApp silently fails to deliver "
            f"anything outside {WHATSAPP_DELIVERABLE}"
        )


def test_transparency_is_flattened_not_dropped():
    """JPEG has no alpha channel, so a transparent PNG must be composited.

    Without this a logo-style PNG arrives with a black background.
    """
    transparent = Image.new("RGBA", (400, 400), (255, 0, 0, 0))
    buffer = io.BytesIO()
    transparent.save(buffer, format="PNG")

    with Image.open(io.BytesIO(_to_jpeg(buffer.getvalue()))) as encoded:
        assert encoded.mode == "RGB"
        assert encoded.getpixel((10, 10)) == (255, 255, 255), "should flatten to white"


def test_large_images_are_downscaled():
    """Meta caps image downloads; an unbounded phone photo would be rejected."""
    with Image.open(io.BytesIO(_to_jpeg(_sample(size=(4000, 3000))))) as encoded:
        assert max(encoded.size) <= 1600


def test_a_non_image_is_refused():
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        _to_jpeg(b"this is not an image")


# ------------------------------------------------- flow picker thumbnails (§191)


def _photo(width: int, height: int, noisy: bool = False) -> bytes:
    """A JPEG. Noisy means incompressible, which is the hard case."""
    import io
    import random

    from PIL import Image

    image = Image.new("RGB", (width, height), (200, 120, 60))
    if noisy:
        random.seed(1)
        image.putdata(
            [
                (random.randrange(256), random.randrange(256), random.randrange(256))
                for _ in range(width * height)
            ]
        )
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=95)
    return out.getvalue()


def test_a_thumbnail_fits_metas_hundred_kilobyte_cap():
    """⚠️ **A HARD REFUSAL FROM META, NOT A GUIDELINE.** Flow JSON 6.0 reduced
    the per-image limit for list components from 300KB to 100KB, and the image
    travels as inline base64 — so the cap applies to the ENCODED string, which
    is what this measures."""
    from app.core.storage import THUMB_MAX_B64_BYTES, thumbnail_b64

    encoded = thumbnail_b64(_photo(2000, 1500, noisy=True))

    assert encoded is not None
    assert len(encoded) <= THUMB_MAX_B64_BYTES
    # Bare base64, no `data:` prefix — the picker's `image` property wants the
    # payload alone.
    assert not encoded.startswith("data:")


def test_a_thumbnail_is_valid_jpeg_that_decodes_back():
    """A string Meta cannot decode is worse than no image: it takes the whole
    screen down rather than one row."""
    import base64
    import io

    from PIL import Image

    from app.core.storage import THUMB_EDGE_PX, thumbnail_b64

    encoded = thumbnail_b64(_photo(1200, 900))

    with Image.open(io.BytesIO(base64.b64decode(encoded))) as decoded:
        assert decoded.format == "JPEG"
        assert max(decoded.size) <= THUMB_EDGE_PX


def test_a_transparent_png_does_not_become_a_black_box():
    """`_to_jpeg` flattens alpha onto white for this reason and the thumbnail
    has to do the same — a logo on transparency otherwise arrives as a black
    square on a menu card."""
    import base64
    import io

    from PIL import Image

    from app.core.storage import thumbnail_b64

    source = Image.new("RGBA", (400, 400), (255, 255, 255, 0))
    buffer = io.BytesIO()
    source.save(buffer, format="PNG")

    encoded = thumbnail_b64(buffer.getvalue())

    with Image.open(io.BytesIO(base64.b64decode(encoded))) as decoded:
        assert decoded.convert("RGB").getpixel((5, 5)) == (255, 255, 255)


def test_an_unreadable_upload_yields_no_thumbnail_rather_than_raising():
    """⚠️ IT RUNS ALONGSIDE AN UPLOAD THAT HAS ALREADY PASSED `_to_jpeg`, so a
    failure here is nobody's fault and must not fail their upload. It costs a
    thumbnail, not a menu photograph."""
    from app.core.storage import thumbnail_b64

    assert thumbnail_b64(b"this is not an image") is None
    assert thumbnail_b64(b"") is None
