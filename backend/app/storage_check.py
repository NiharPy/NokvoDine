"""Prove object storage is configured correctly, wherever this is running.

    python -m app.storage_check

⚠️ THIS SHIPS IN THE IMAGE BECAUSE THE ANSWER IS DIFFERENT ON EVERY HOST.
Storage is four environment variables, and each of them can be wrong in a way
that looks fine: a stale access key id reads as a deleted key, a capitalised
region reads as a bad secret, and a bucket in the wrong region answers
`NoSuchBucket` exactly as a missing one does. None of that is answerable from a
laptop about a droplet, so the check runs where the credentials are.

⚠️ AND IT CHECKS BOTH DIRECTIONS, WHICH IS THE PART A SINGLE TEST WOULD MISS.
Menu photos and KYC documents now write to ONE bucket with opposite
requirements:

    a menu photo MUST be world-readable   WhatsApp fetches media by URL,
                                          unauthenticated; a private one is an
                                          image Meta cannot render
    a KYC document MUST NOT BE            it is somebody's business PAN

Verifying only the first makes a disclosure invisible; verifying only the second
makes every dish photo silently disappear from diners' conversations. So this
uploads one of each, fetches both anonymously, and reports the pair.

It prints findings, never a credential, and deletes everything it creates.
"""

from __future__ import annotations

import asyncio
import io
import sys
from urllib.parse import urlsplit

import httpx
from fastapi import UploadFile

from app.core import storage
from app.core.config import settings

PDF = b"%PDF-1.7\nnokvo storage check\n%%EOF\n"
PREFIX = "storage-check"


def _ok(label: str, passed: bool, detail: str = "") -> bool:
    mark = "OK  " if passed else "FAIL"
    print(f"  [{mark}] {label}{(' — ' + detail) if detail else ''}")
    return passed


async def _document() -> bool:
    upload = UploadFile(
        file=io.BytesIO(PDF),
        filename="check.pdf",
        headers={"content-type": "application/pdf"},
    )
    blob, content_type, size = await storage.upload_document(upload, PREFIX)
    passed = True
    try:
        passed &= _ok(
            "document stored untouched",
            size == len(PDF) and content_type == "application/pdf",
            f"{size} bytes, {content_type}",
        )

        # ⚠️ THE ONE THAT MATTERS. A KYC document reachable by guessing a UUID
        # is the entire failure the private path exists to prevent.
        origin = (
            f"https://{settings.spaces_bucket}."
            f"{settings.spaces_region}.digitaloceanspaces.com/{blob}"
        )
        async with httpx.AsyncClient(timeout=20) as http:
            anon = await http.get(origin)
        passed &= _ok(
            "document is NOT publicly readable",
            anon.status_code in (401, 403, 404),
            f"anonymous GET returned {anon.status_code}",
        )

        url = await storage.document_url(blob)
        async with httpx.AsyncClient(timeout=20) as http:
            signed = await http.get(url)
        passed &= _ok(
            "pre-signed read works",
            signed.status_code == 200 and signed.content == PDF,
            f"HTTP {signed.status_code}",
        )
    finally:
        await storage.delete_blob(blob)
    return passed


async def _image() -> bool:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (180, 30, 30)).save(buf, format="PNG")
    buf.seek(0)
    upload = UploadFile(
        file=buf, filename="check.png", headers={"content-type": "image/png"}
    )
    url, blob, _thumb = await storage.upload_image(upload, PREFIX)
    # ⚠️ **THE HOST IS PRINTED BECAUSE A MISMATCH HERE IS INVISIBLE (§222).**
    # `next/image` refuses a host absent from `NEXT_PUBLIC_IMAGE_HOST`, and
    # `dine/market/Cover.tsx` catches the error and falls through to its
    # typographic tier — so a restaurant cover on an unlisted host looks exactly
    # like a restaurant that never uploaded one. Nothing else in the product can
    # tell an operator which host the backend is emitting, and that variable is
    # baked into the frontend bundle at build time, so the two can only be
    # compared by reading them.
    host = urlsplit(url).netloc
    print(f"  images served from: {host}")
    print(
        "         NEXT_PUBLIC_IMAGE_HOST must CONTAIN this host (it is a\n"
        "         comma-separated list, and it is baked in at build time —\n"
        "         changing it needs a frontend rebuild)."
    )
    if not settings.spaces_cdn_host:
        print(
            "  [WARN] SPACES_CDN_HOST is unset, so URLs point at the origin\n"
            "         bucket rather than the CDN. That is a different hostname\n"
            "         from the one a deployment with a CDN would allow-list."
        )
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
            anon = await http.get(url)
        # ⚠️ THE OPPOSITE REQUIREMENT, ON THE SAME BUCKET. See the module
        # docstring: a private menu photo is one WhatsApp cannot render.
        return _ok(
            "menu photo IS publicly readable",
            anon.status_code == 200,
            f"anonymous GET returned {anon.status_code}",
        )
    finally:
        await storage.delete_blob(blob)


async def main() -> int:
    print("object storage check")
    if not storage.documents_configured():
        print(
            "  [FAIL] SPACES_KEY, SPACES_SECRET, SPACES_BUCKET and "
            "SPACES_REGION are not all set.\n"
            "         KYC uploads refuse rather than falling back to "
            "public-read storage, so onboarding is blocked until they are."
        )
        return 1

    print(f"  bucket: {settings.spaces_bucket}  region: {settings.spaces_region}")
    if settings.spaces_region != settings.spaces_region.lower():
        # Defensive: the validator normalises this, so seeing it here means the
        # validator was bypassed or removed.
        print("  [FAIL] region is not lowercase; SigV4 will not match")
        return 1

    passed = True
    try:
        await storage.head_bucket()
        passed &= _ok("bucket exists and the key reaches it", True)
    except Exception as exc:  # noqa: BLE001 — the message is the finding
        name = type(exc).__name__
        hint = ""
        if "InvalidAccessKeyId" in str(exc):
            # Verified the hard way: regenerating a Spaces key changes the ID,
            # not just the secret, and pairing a new secret with the old id
            # reads like a deleted key rather than a mismatched pair.
            hint = " — the access key ID may be stale; `doctl spaces keys list`"
        elif "SignatureDoesNotMatch" in str(exc):
            hint = " — check the secret, and that the region is lowercase"
        _ok("bucket exists and the key reaches it", False, f"{name}{hint}")
        return 1

    passed &= await _document()
    passed &= await _image()

    print()
    print("PASS — storage is correct" if passed else "FAILED — see above")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
