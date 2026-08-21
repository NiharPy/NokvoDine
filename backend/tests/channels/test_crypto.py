"""Provider credentials at rest.

The property that matters is not "encryption works" — Fernet's authors tested
that. It is that an unset or rotated-out key produces a REFUSAL rather than
plaintext or a silently unreadable row.
"""

from __future__ import annotations

import pytest

from app.core import crypto
from app.core.config import settings


@pytest.fixture
def key(monkeypatch):
    k = crypto.generate_key()
    monkeypatch.setattr(settings, "whatsapp_credentials_key", k)
    crypto.reset_cache()
    yield k
    crypto.reset_cache()


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_credentials_key", "")
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def test_round_trip(key):
    token = crypto.encrypt("sk-gupshup-app-token")
    assert token != "sk-gupshup-app-token"
    assert crypto.decrypt(token) == "sk-gupshup-app-token"


def test_json_bundle_round_trip(key):
    bundle = {"app_token": "abc", "access_token": "def"}
    assert crypto.decrypt_json(crypto.encrypt_json(bundle)) == bundle


def test_empty_bundle_is_not_an_error(key):
    """A row created at Connect legitimately holds no credentials yet."""
    assert crypto.decrypt_json(None) == {}
    assert crypto.decrypt_json("") == {}


def test_unset_key_refuses_rather_than_storing_plaintext(no_key):
    assert crypto.configured() is False
    with pytest.raises(crypto.CredentialsUnavailable, match="unset"):
        crypto.encrypt("sk-gupshup-app-token")
    with pytest.raises(crypto.CredentialsUnavailable, match="unset"):
        crypto.decrypt_json("anything")


def test_invalid_key_refuses(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_credentials_key", "not-a-fernet-key")
    crypto.reset_cache()
    try:
        assert crypto.configured() is False
        with pytest.raises(crypto.CredentialsUnavailable, match="not a valid Fernet"):
            crypto.encrypt("x")
    finally:
        crypto.reset_cache()


def test_rotation_reads_old_and_writes_new(monkeypatch):
    """Prepend a new key, and existing rows must stay readable.

    This is the whole reason the setting takes a list. Without it, rotating the
    key means every connected restaurant's token becomes unreadable at the
    moment of deploy — which is an outage across every tenant at once.
    """
    old = crypto.generate_key()
    monkeypatch.setattr(settings, "whatsapp_credentials_key", old)
    crypto.reset_cache()
    written_with_old = crypto.encrypt("sk-old")

    new = crypto.generate_key()
    monkeypatch.setattr(settings, "whatsapp_credentials_key", f"{new},{old}")
    crypto.reset_cache()

    # The old row is still readable...
    assert crypto.decrypt(written_with_old) == "sk-old"
    # ...and new writes use the new key, so dropping `old` later is safe once
    # rows have been re-saved.
    written_with_new = crypto.encrypt("sk-new")
    monkeypatch.setattr(settings, "whatsapp_credentials_key", new)
    crypto.reset_cache()
    assert crypto.decrypt(written_with_new) == "sk-new"

    with pytest.raises(crypto.CredentialsUnavailable, match="rotated"):
        crypto.decrypt(written_with_old)

    crypto.reset_cache()
