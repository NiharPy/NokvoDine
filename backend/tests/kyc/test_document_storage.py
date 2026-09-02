"""KYC documents are stored privately, or not at all.

⚠️ THE PROPERTY UNDER TEST IS AN ABSENCE. `upload_image` passes
`ACL="public-read"`; `upload_document` must pass no ACL at all, because Spaces
defaults to private and asking for nothing is what keeps it that way. An absence
is exactly the kind of thing an edit "tidying up the inconsistency" would
remove, so it is asserted rather than left to a comment.
"""

from __future__ import annotations

import io
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, UploadFile

from app.core import storage

PDF = b"%PDF-1.7\n" + b"x" * 512
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 512
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 512

pytestmark = pytest.mark.asyncio


def _upload(raw: bytes, content_type: str, filename: str = "doc.pdf") -> UploadFile:
    return UploadFile(
        file=io.BytesIO(raw),
        filename=filename,
        headers={"content-type": content_type},
    )


@pytest.fixture
def spaces(monkeypatch):
    """A fake S3 that records exactly what it was asked to do."""
    client = MagicMock()
    client.put_object = AsyncMock()
    client.generate_presigned_url = AsyncMock(return_value="https://signed.example/x")
    client.head_bucket = AsyncMock()

    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=client)
    ctx.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(storage, "_spaces", lambda: ctx)
    monkeypatch.setattr(storage, "_spaces_configured", lambda: True)
    return client


async def test_a_document_is_never_public_read(spaces):
    """⚠️ THE ONE THAT MATTERS. A PAN card must not be world-readable."""
    await storage.upload_document(_upload(PDF, "application/pdf"), "1")

    kwargs = spaces.put_object.call_args.kwargs
    assert "ACL" not in kwargs, (
        "upload_document passed an ACL. Spaces defaults to private and "
        "upload_image has to ASK for public-read — passing nothing is what "
        "keeps a KYC document private."
    )


async def test_a_document_is_not_transcoded(spaces):
    """A PDF through `_to_jpeg` is a destroyed document, not a converted one."""
    await storage.upload_document(_upload(PDF, "application/pdf"), "1")

    assert spaces.put_object.call_args.kwargs["Body"] == PDF


async def test_documents_land_under_their_own_prefix(spaces):
    """So a bucket policy can be scoped to exactly the private objects."""
    blob, content_type, size = await storage.upload_document(
        _upload(PDF, "application/pdf"), "restaurant-7"
    )

    assert blob.startswith(f"{storage.DOCUMENT_PREFIX}/restaurant-7/")
    assert blob.endswith(".pdf")
    assert content_type == "application/pdf"
    assert size == len(PDF)


async def test_the_filename_never_reaches_the_key(spaces):
    """A user-supplied name is a path-traversal and an overwrite vector."""
    blob, _, _ = await storage.upload_document(
        _upload(PDF, "application/pdf", filename="../../etc/passwd.pdf"), "1"
    )

    assert ".." not in blob
    assert "passwd" not in blob


async def test_refuses_when_storage_is_unconfigured(monkeypatch):
    """⚠️ REFUSES RATHER THAN FALLING BACK.

    `upload_image` falls back to Azure when SPACES_* is empty, and that
    container is public-read. A document inheriting that fallback would turn a
    missing setting into a disclosure.
    """
    monkeypatch.setattr(storage, "_spaces_configured", lambda: False)

    with pytest.raises(storage.DocumentStorageUnavailable):
        await storage.upload_document(_upload(PDF, "application/pdf"), "1")


async def test_a_mislabelled_file_is_refused(spaces):
    """The declared content type is a claim by the caller, not a fact."""
    with pytest.raises(HTTPException) as exc:
        await storage.upload_document(
            _upload(b"MZ\x90\x00 this is a windows executable", "application/pdf"), "1"
        )
    assert exc.value.status_code == 422
    assert not spaces.put_object.called


async def test_an_unsupported_type_is_refused(spaces):
    with pytest.raises(HTTPException) as exc:
        await storage.upload_document(_upload(b"<svg/>", "image/svg+xml"), "1")
    assert exc.value.status_code == 422
    assert not spaces.put_object.called


async def test_photographs_are_accepted(spaces):
    """An owner photographs the certificate as often as they scan it."""
    for raw, ct in ((JPEG, "image/jpeg"), (PNG, "image/png")):
        blob, _, _ = await storage.upload_document(_upload(raw, ct), "1")
        assert blob.startswith(storage.DOCUMENT_PREFIX)


async def test_a_document_over_the_cap_is_refused(spaces):
    big = b"%PDF-" + b"x" * (storage.MAX_DOCUMENT_BYTES + 1)
    with pytest.raises(HTTPException) as exc:
        await storage.upload_document(_upload(big, "application/pdf"), "1")
    assert exc.value.status_code == 413
    assert "Document" in exc.value.detail


async def test_the_image_cap_is_unchanged_by_the_document_cap(spaces):
    """The two limits are different numbers for different reasons."""
    assert storage.MAX_UPLOAD_BYTES == 5 * 1024 * 1024
    assert storage.MAX_DOCUMENT_BYTES > storage.MAX_UPLOAD_BYTES


async def test_a_download_link_is_short_lived_and_not_cdn(spaces):
    """⚠️ ORIGIN, NOT EDGE. A signed URL is bound to the host it was signed for,
    and an edge would cache a response meant for one reader."""
    url = await storage.document_url("kyc/1/abc.pdf")

    assert url == "https://signed.example/x"
    params = spaces.generate_presigned_url.call_args
    assert params.kwargs["ExpiresIn"] == storage.DOCUMENT_URL_TTL_SECONDS
    assert storage.DOCUMENT_URL_TTL_SECONDS <= 900


async def test_no_durable_url_is_returned_by_upload(spaces):
    """Returning one would invite it into a column and make private unlisted."""
    result = await storage.upload_document(_upload(PDF, "application/pdf"), "1")

    assert len(result) == 3
    assert not any(isinstance(x, str) and x.startswith("http") for x in result)


async def test_the_region_is_normalised_to_lowercase(monkeypatch):
    """⚠️ DIGITALOCEAN PRINTS REGIONS IN CAPS AND SIGNS THEM IN LOWERCASE.

    The console shows `SFO3`, so that is what gets copied into an env file. The
    endpoint hostname is lowercase, and — the part that actually bites — the
    region is an input to the SigV4 signature, so a capitalised one fails with
    `SignatureDoesNotMatch`: an error that says nothing about capitalisation and
    sends whoever hit it looking at their secret key instead.

    Verified against the real bucket: `SFO3` in the env, `sfo3` at the endpoint.
    """
    from app.core.config import Settings

    assert Settings(spaces_region="SFO3").spaces_region == "sfo3"
    assert Settings(spaces_region="  BLR1 ").spaces_region == "blr1"
    assert Settings(spaces_region="nyc3").spaces_region == "nyc3"
