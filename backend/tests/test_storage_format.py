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
