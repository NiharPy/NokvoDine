"""The deploy gate, and the four failures it has to tell apart.

⚠️ THE VALUE OF THIS COMMAND IS ITS DIAGNOSIS, NOT ITS VERDICT. "PayU is not
working" is something anybody can establish in a minute; which of a wrong salt,
a salt-version mix-up, an un-allowlisted IP and an inactive account it is, is
the part that costs an afternoon. So these tests assert on what it SAYS.
"""

from __future__ import annotations

import pytest

from app.billing import payu, preflight
from app.core.config import settings


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "testkey")
    monkeypatch.setattr(settings, "payu_salt", "testsalt-thirty-two-characters!!")
    monkeypatch.setattr(settings, "payu_mode", "test")
    monkeypatch.setattr(settings, "payu_callback_token", "token")
    monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")
    monkeypatch.setattr(settings, "environment", "development")


def _answers(monkeypatch, body):
    async def verify_payment(txnid):
        return body

    monkeypatch.setattr(payu, "verify_payment", verify_payment)


def _raises(monkeypatch, exc):
    async def verify_payment(txnid):
        raise exc

    monkeypatch.setattr(payu, "verify_payment", verify_payment)


async def test_a_good_deployment_passes(monkeypatch):
    _answers(monkeypatch, {"status": 0, "msg": "0 out of 1 Transactions Fetched"})
    ok, lines = await preflight.run()
    assert ok is True
    assert any("accepted the hash" in line for line in lines)


async def test_a_rejected_hash_names_the_salt_version_first(monkeypatch):
    """⚠️ THE PRODUCTION FAILURE, AND THE REASON THIS FILE EXISTS.

    PayU answers `Invalid Hash.` for a wrong salt, a v1/v2 mix-up AND an
    inactive merchant account. The command has to rank them, because the
    message alone sends people to check the thing that is least likely wrong.
    """
    _answers(monkeypatch, {"status": 0, "msg": "Invalid Hash."})
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "DIFFERENT SALT" in text
    assert "v1 and v2" in text
    assert "not activated" in text


async def test_a_rejected_hash_rules_out_allowlisting(monkeypatch):
    """⚠️ Otherwise the first thing anybody does is raise an IP ticket with
    PayU and wait two days for an answer that was never the problem."""
    _answers(monkeypatch, {"status": 0, "msg": "Invalid Hash."})
    _, lines = await preflight.run()
    assert "NOT an allowlisting problem" in "\n".join(lines)


async def test_an_unreachable_payu_points_at_allowlisting(monkeypatch):
    """The opposite failure, and the opposite advice."""
    _raises(monkeypatch, payu.PayUError("could not reach PayU: timed out"))
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "allowlisting" in text
    assert "info.payu.in" in text


async def test_missing_credentials_refuse_to_probe(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "")
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "REFUSING TO PROBE" in text
    assert "no restaurant can be onboarded" in text


async def test_an_unset_callback_token_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "payu_callback_token", "")
    _answers(monkeypatch, {"msg": "0 out of 1 Transactions Fetched"})
    ok, lines = await preflight.run()
    assert ok is False
    assert "never be recorded" in "\n".join(lines)


async def test_an_unset_public_base_url_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "")
    _answers(monkeypatch, {"msg": "0 out of 1 Transactions Fetched"})
    ok, lines = await preflight.run()
    assert ok is False
    assert "no address for PayU to return" in "\n".join(lines)


async def test_production_on_test_mode_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    _answers(monkeypatch, {"msg": "0 out of 1 Transactions Fetched"})
    ok, lines = await preflight.run()
    assert ok is False
    assert "collect nothing" in "\n".join(lines)


async def test_development_on_live_mode_is_refused(monkeypatch):
    """⚠️ The worse direction: a laptop that can charge a real card."""
    monkeypatch.setattr(settings, "payu_mode", "live")
    _answers(monkeypatch, {"msg": "0 out of 1 Transactions Fetched"})
    ok, lines = await preflight.run()
    assert ok is False
    assert "charge a real card" in "\n".join(lines)


async def test_the_salt_is_never_printed(monkeypatch):
    """⚠️ The failure it most often reports is "your salt is wrong", which is
    exactly when somebody pastes a terminal into a ticket."""
    _answers(monkeypatch, {"status": 0, "msg": "Invalid Hash."})
    _, lines = await preflight.run()
    text = "\n".join(lines)
    assert settings.payu_salt not in text
    assert "…" in text


async def test_it_says_what_it_has_not_proven(monkeypatch):
    """A green check that implied more than it tested would be worse than none."""
    _answers(monkeypatch, {"msg": "0 out of 1 Transactions Fetched"})
    _, lines = await preflight.run()
    text = "\n".join(lines)
    assert "reverse hash" in text
    assert "pre_debit_SI" in text
    assert "ENABLED on the account" in text
