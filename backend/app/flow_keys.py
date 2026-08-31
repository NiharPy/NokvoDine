"""Generate the Flow keypair, and hand Meta the public half.

    python -m app.flow_keys generate          # prints both halves
    python -m app.flow_keys upload            # uploads the public key
    python -m app.flow_keys show              # what Meta currently holds

⚠️ THE ORDER MATTERS WHEN ROTATING, AND GETTING IT WRONG IS INVISIBLE.
Meta encrypts with whatever public key it last accepted. So:

    1. generate
    2. upload the NEW public key
    3. only then swap FLOW_PRIVATE_KEY and restart

Swapping the private key first makes every in-flight request undecryptable.
That surfaces as a 421 and a flow that will not open, with nothing in the logs
naming the cause — README §2's trap, in a new place.

⚠️ THE PRIVATE HALF IS PRINTED ONCE AND STORED NOWHERE. This writes no file: a
private key on disk beside the repository is a private key that reaches a
backup, a laptop and eventually a screenshot. Copy it into the environment and
let the terminal scroll.
"""

from __future__ import annotations

import asyncio
import sys

import httpx

from app.channels.meta import GRAPH_VERSION
from app.chat import flow_crypto
from app.core.config import settings


def _usage() -> int:
    print(__doc__)
    return 2


def generate() -> int:
    private, public = flow_crypto.generate_keys(
        settings.flow_private_key_passphrase or None
    )
    print("# --- FLOW_PRIVATE_KEY (into the environment, nowhere else) ---")
    print(private)
    print("# --- public half (upload with: python -m app.flow_keys upload) ---")
    print(public)
    print(
        "\n⚠️  Upload the public key BEFORE swapping FLOW_PRIVATE_KEY. "
        "Meta encrypts with whatever it last accepted."
    )
    return 0


async def _upload() -> int:
    if not flow_crypto.configured():
        print("FLOW_PRIVATE_KEY is unset — nothing to derive a public key from.")
        return 1
    if not (settings.platform_phone_number_id and settings.platform_access_token):
        print("PLATFORM_PHONE_NUMBER_ID / PLATFORM_ACCESS_TOKEN are unset.")
        return 1

    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(
        settings.flow_private_key.encode(),
        password=(
            settings.flow_private_key_passphrase.encode()
            if settings.flow_private_key_passphrase
            else None
        ),
    )
    public = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()

    url = (
        f"https://graph.facebook.com/{GRAPH_VERSION}/"
        f"{settings.platform_phone_number_id}/whatsapp_business_encryption"
    )
    async with httpx.AsyncClient(timeout=20.0) as http:
        response = await http.post(
            url,
            data={"business_public_key": public},
            headers={"Authorization": f"Bearer {settings.platform_access_token}"},
        )

    print(response.status_code, response.text[:400])
    if response.status_code >= 400:
        return 1

    # ⚠️ READ THE WRITE BACK. Meta returns 200 for a request it accepted, which
    # is not the same as a key it is using — the same distinction §2's
    # subscription read-back and §42's currency incident both turned on.
    print("\nreading it back:")
    return await _show()


async def _show() -> int:
    url = (
        f"https://graph.facebook.com/{GRAPH_VERSION}/"
        f"{settings.platform_phone_number_id}/whatsapp_business_encryption"
    )
    async with httpx.AsyncClient(timeout=20.0) as http:
        response = await http.get(
            url,
            headers={"Authorization": f"Bearer {settings.platform_access_token}"},
        )
    print(response.status_code, response.text[:600])
    return 0 if response.status_code < 400 else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return _usage()
    command = argv[1]
    if command == "generate":
        return generate()
    if command == "upload":
        return asyncio.run(_upload())
    if command == "show":
        return asyncio.run(_show())
    return _usage()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
