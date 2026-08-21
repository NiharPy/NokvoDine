"""Encrypting provider credentials at rest.

README §7's data-model sketch says the WhatsApp access token is "encrypted at
rest", and this is that. It matters more here than for most secrets: a
`whatsapp_accounts` row holds a token that can send messages AS a restaurant to
its own customers. A database dump that leaks those is not a NOKVO incident, it
is an incident at every restaurant in the table simultaneously.

FERNET, NOT SOMETHING CLEVERER. `cryptography` is already a dependency (via
`azure-storage-blob`), Fernet is authenticated (AES-CBC + HMAC), and it carries
its own timestamp and versioning. Rolling our own AEAD wrapper here would be
inventing a cryptography problem nobody has.

UNSET KEY MEANS REFUSE, NOT PLAINTEXT. The same fail-closed shape as
`diner_api_key` (`app/api/diner.py:require_agent_key`) and
`azure_storage_connection_string`. A missing key must never silently degrade to
storing tokens in the clear — that is the failure that looks like it worked.

KEY ROTATION is supported by `whatsapp_credentials_key` accepting a
comma-separated list: the FIRST key encrypts, and ALL of them are tried on
decrypt. Rotating is therefore: prepend a new key, deploy, re-save the rows,
drop the old key — with no window where existing rows cannot be read.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings


class CredentialsUnavailable(RuntimeError):
    """No usable key. Callers turn this into a 503, never a plaintext write."""


def generate_key() -> str:
    """A fresh key, for `whatsapp-credentials-key` in Key Vault."""
    return Fernet.generate_key().decode()


@lru_cache(maxsize=1)
def _cipher() -> MultiFernet:
    raw = (settings.whatsapp_credentials_key or "").strip()
    if not raw:
        raise CredentialsUnavailable(
            "whatsapp_credentials_key is unset — refusing to store or read "
            "provider credentials. Set it from Key Vault "
            "(nokvo-dine-kv-82cdcc / whatsapp-credentials-key)."
        )
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    try:
        return MultiFernet([Fernet(k) for k in keys])
    except (ValueError, TypeError) as exc:
        raise CredentialsUnavailable(
            f"whatsapp_credentials_key is not a valid Fernet key: {exc}"
        ) from exc


def configured() -> bool:
    """Whether credentials can be read and written at all."""
    try:
        _cipher()
    except CredentialsUnavailable:
        return False
    return True


def reset_cache() -> None:
    """Drop the cached cipher. For tests and for a key change without a restart."""
    _cipher.cache_clear()


def encrypt(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _cipher().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        # Almost always a key that was rotated out rather than corruption. Say
        # so, because the two have completely different fixes.
        raise CredentialsUnavailable(
            "stored credential could not be decrypted with any configured key "
            "— was whatsapp_credentials_key rotated without re-saving rows?"
        ) from exc


def encrypt_json(payload: dict[str, Any]) -> str:
    """Encrypt a whole credential bundle.

    Stored as one opaque string rather than a column per secret. Adding a
    provider that needs a fourth token then costs no migration, and there is
    exactly one place where a credential could accidentally be selected into a
    log line.
    """
    return encrypt(json.dumps(payload, separators=(",", ":"), sort_keys=True))


def decrypt_json(token: str | None) -> dict[str, Any]:
    """Decrypt a bundle. A null/empty column is an empty bundle, not an error.

    A row that exists before onboarding has finished legitimately holds no
    credentials yet, and that is not the same failure as a key mismatch.
    """
    if not token:
        return {}
    return json.loads(decrypt(token))
