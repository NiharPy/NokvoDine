"""The encryption a data-exchange Flow runs on.

⚠️ THIS IS THE STACK §44 DECLINED, AND THE REASON IT IS HERE NOW HAS CHANGED.
Every other Flow in this product is static: everything the diner sees is baked
into the message at send time, which buys correctness for nothing — no keypair,
no rotation, no endpoint, no health check. That is still the right trade for the
cart and the customize flow, whose data is fresh the moment it is sent.

The order tracker is the one flow where it is not. An order moves for forty
minutes after the message goes out, and a static tracker shows the diner what
was true when the kitchen accepted. Making it live is what allows the separate
"cooking / ready / on its way / delivered" messages to stop — four notifications
replaced by one surface that is correct whenever it is opened.

HOW META'S PROTOCOL WORKS, AND THE PARTS THAT BITE

    request   { encrypted_flow_data, encrypted_aes_key, initial_vector }

    1. RSA-OAEP(SHA-256) decrypt `encrypted_aes_key` with OUR private key.
       That yields a one-use AES-256 key, minted by Meta per request.
    2. AES-256-GCM decrypt `encrypted_flow_data` with it. ⚠️ THE LAST 16 BYTES
       ARE THE TAG, not ciphertext — GCM in this library takes them as a
       separate argument, and passing the whole blob decrypts to nothing with
       an error that says only "InvalidTag".
    3. Answer with AES-256-GCM using the SAME key and a FLIPPED IV — every byte
       bitwise-inverted. ⚠️ REUSING THE IV IS THE MISTAKE THAT LOOKS LIKE IT
       WORKS: encryption succeeds, the response is well-formed, and the client
       silently fails to open it. Meta specifies the flip precisely because a
       key must never encrypt twice under one nonce.
    4. Return base64 of (ciphertext || tag) as a RAW STRING with
       `text/plain` — not JSON, not quoted. A JSON-encoded string is a
       different body and the client rejects it.

⚠️ AND THE PRIVATE KEY NEVER LEAVES THIS PROCESS. Only the PUBLIC half is
uploaded to Meta. A deployment with no key configured refuses every request
rather than degrading — there is no meaningful fallback for "we could not
decrypt what you sent", and pretending otherwise would answer a health check
that should have failed.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

log = logging.getLogger("nokvo.chat.flow_crypto")

#: GCM's authentication tag, appended to the ciphertext by Meta and expected
#: appended by them in return.
TAG_BYTES = 16

#: Meta's own recommendation, and what `generate_keys` produces.
KEY_BITS = 2048


class FlowCryptoError(RuntimeError):
    """Anything that stops a request being read or an answer being sealed."""


class NotConfigured(FlowCryptoError):
    """No private key on this deployment. Never reaches Meta as a stack trace."""


@dataclass(frozen=True, slots=True)
class Request:
    """One decrypted call from a diner's open Flow."""

    #: `ping`, `INIT`, `data_exchange`, or `BACK`.
    action: str
    #: Which screen they are on. Absent on a health check.
    screen: str | None
    #: What that screen submitted.
    data: dict
    #: The token minted when the message was sent — for the tracker, the
    #: order's own tracking token, which is what identifies the order.
    flow_token: str | None
    version: str

    #: Kept so the response can be sealed under the same key.
    aes_key: bytes
    iv: bytes


def configured() -> bool:
    """Whether the PROCESS-WIDE key is set. Kept for the platform number only.

    ⚠️ NO LONGER THE QUESTION THE FLOW ENDPOINT ASKS. Meta registers the public
    key against a PHONE NUMBER, and NOKVO sends a tracker from each
    restaurant's own number — so "is this deployment configured" was always the
    wrong question and answering it hid the real one for weeks: every tenant's
    number had no key at all. `app/api/flows.py` now asks per account.
    """
    return bool(settings.flow_private_key)


def _private_key(private_pem: str, passphrase: str | None = None):
    """Load one PEM. THE KEY IS AN ARGUMENT, NOT A SETTING.

    ⚠️ THIS SIGNATURE IS THE WHOLE FIX. It used to read
    `settings.flow_private_key`, which is one key for one process — and Meta's
    encryption is keyed to the phone number a flow is sent FROM, of which this
    platform has one per restaurant. A global key can only ever serve one of
    them, and it served the one nobody sends a tracker from.
    """
    if not private_pem:
        raise NotConfigured("no flow private key for this account")
    try:
        return serialization.load_pem_private_key(
            private_pem.encode(),
            password=passphrase.encode() if passphrase else None,
        )
    except Exception as exc:  # noqa: BLE001 — a bad key is a config error
        raise NotConfigured(f"flow private key could not be loaded: {exc}") from exc


def generate_keys(passphrase: str | None = None) -> tuple[str, str]:
    """A fresh keypair, as (private PEM, public PEM).

    Used by an operator once, not by the running app. The public half goes to
    Meta through `POST /{phone_number_id}/whatsapp_business_encryption`; the
    private half goes in the environment and nowhere else.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    encryption = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    private = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=encryption,
    ).decode()
    public = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private, public


def decrypt(body: dict, private_pem: str, passphrase: str | None = None) -> Request:
    """Open one request from Meta, using THIS ACCOUNT's private key.

    Raises `FlowCryptoError` on anything malformed. The caller answers 421 to a
    decryption failure — Meta's own signal to refresh the public key — and 4xx
    to everything else, because a request we cannot read is one we must not
    guess at.
    """
    try:
        encrypted_key = base64.b64decode(body["encrypted_aes_key"])
        encrypted_data = base64.b64decode(body["encrypted_flow_data"])
        iv = base64.b64decode(body["initial_vector"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FlowCryptoError(f"malformed flow request: {exc}") from exc

    try:
        aes_key = _private_key(private_pem, passphrase).decrypt(
            encrypted_key,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except NotConfigured:
        raise
    except Exception as exc:  # noqa: BLE001
        # The signal Meta reads as "your public key is stale" — see the route.
        raise FlowCryptoError(f"could not unwrap the AES key: {exc}") from exc

    # ⚠️ THE TAG IS THE LAST 16 BYTES AND IS NOT CIPHERTEXT. `AESGCM.decrypt`
    # takes them together, but only because it splits them itself — handing it
    # a blob with the tag missing, or with the tag counted twice, fails with an
    # `InvalidTag` that says nothing about which.
    if len(encrypted_data) <= TAG_BYTES:
        raise FlowCryptoError("flow payload is too short to contain a tag")

    try:
        plain = AESGCM(aes_key).decrypt(iv, encrypted_data, None)
        payload = json.loads(plain.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise FlowCryptoError(f"could not decrypt the flow payload: {exc}") from exc

    if not isinstance(payload, dict):
        raise FlowCryptoError("flow payload was not an object")

    return Request(
        action=str(payload.get("action") or ""),
        screen=payload.get("screen"),
        data=payload.get("data") or {},
        flow_token=payload.get("flow_token"),
        version=str(payload.get("version") or ""),
        aes_key=aes_key,
        iv=iv,
    )


def encrypt(response: dict, request: Request) -> str:
    """Seal an answer under the same key, with the IV inverted.

    ⚠️ THE FLIP IS NOT DECORATION. Encrypting the response under the request's
    own IV succeeds, produces a well-formed body, and leaves the client unable
    to open it — a failure with no error anywhere on our side. A key must never
    encrypt twice under one nonce, and Meta specifies the inversion so both
    sides derive the second nonce without exchanging it.

    Returns base64 of (ciphertext || tag). The route sends it as `text/plain`:
    a raw string, not JSON, because a quoted string is a different body.
    """
    flipped = bytes(byte ^ 0xFF for byte in request.iv)
    sealed = AESGCM(request.aes_key).encrypt(
        flipped, json.dumps(response).encode("utf-8"), None
    )
    return base64.b64encode(sealed).decode("utf-8")
