"""The deploy gate, and the four failures it has to tell apart.

⚠️ THE VALUE OF THIS COMMAND IS ITS DIAGNOSIS, NOT ITS VERDICT. "Cashfree is
not working" is something anybody can establish in a minute; which of a
sandbox/production credential mix, a pair from two accounts, an un-allowlisted
IP and an inactive account it is, is the part that costs an afternoon. So these
tests assert on what it SAYS.
"""

from __future__ import annotations

import pytest

from app.billing import cashfree, preflight
from app.core.config import settings


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "cashfree_app_id", "TEST123")
    monkeypatch.setattr(
        settings, "cashfree_secret_key", "cfsk-thirty-two-characters!!!!!"
    )
    monkeypatch.setattr(settings, "cashfree_webhook_secret", "cf-webhook-secret")
    monkeypatch.setattr(settings, "cashfree_mode", "sandbox")
    monkeypatch.setattr(settings, "billing_callback_token", "token")
    monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")
    monkeypatch.setattr(settings, "environment", "development")


def _answers(monkeypatch, exc=None):
    """The probe reads an order that does not exist — see `preflight.run`.

    A `CashfreeError` naming "not found" is the GOOD case: it proves the
    credential was accepted and the account resolved. `exc=None` stands for the
    same thing without raising.
    """
    async def get_order(order_id):
        if exc is not None:
            raise exc
        return {"order_id": order_id}

    monkeypatch.setattr(cashfree, "get_order", get_order)


def _raises(monkeypatch, exc):
    _answers(monkeypatch, exc)


async def test_a_good_deployment_passes(monkeypatch):
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    ok, lines = await preflight.run()
    assert ok is True
    assert any("accepted the credentials" in line for line in lines)


async def test_a_rejected_credential_names_the_environment_mix_first(monkeypatch):
    """⚠️ THE PRODUCTION FAILURE, AND THE REASON THIS FILE EXISTS.

    Cashfree answers `authentication failed` for a sandbox pair pointed at
    production, a pair from two accounts AND an account that is not activated.
    The command has to rank them, because the message alone sends people to
    check the thing that is least likely wrong.
    """
    _raises(monkeypatch, cashfree.CashfreeError("authentication Failed"))
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "different environments" in text
    assert "different accounts" in text
    assert "not activated" in text


async def test_a_rejected_credential_rules_out_allowlisting(monkeypatch):
    """⚠️ Otherwise the first thing anybody does is raise an IP ticket and wait
    two days for an answer that was never the problem."""
    _raises(monkeypatch, cashfree.CashfreeError("authentication Failed"))
    _, lines = await preflight.run()
    assert "NOT an allowlisting problem" in "\n".join(lines)


async def test_an_unreachable_gateway_points_at_allowlisting(monkeypatch):
    """The opposite failure, and the opposite advice."""
    _raises(monkeypatch, cashfree.CashfreeError("could not reach Cashfree: timed out"))
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "allowlisting" in text


async def test_missing_credentials_refuse_to_probe(monkeypatch):
    monkeypatch.setattr(settings, "cashfree_app_id", "")
    ok, lines = await preflight.run()
    text = "\n".join(lines)
    assert ok is False
    assert "REFUSING TO PROBE" in text
    assert "no restaurant can be onboarded" in text


async def test_an_unset_callback_token_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "billing_callback_token", "")
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    ok, lines = await preflight.run()
    assert ok is False
    assert "never be recorded" in "\n".join(lines)


async def test_an_unset_public_base_url_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "")
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    ok, lines = await preflight.run()
    assert ok is False
    assert "no address for Cashfree to return" in "\n".join(lines)


async def test_production_on_test_mode_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    ok, lines = await preflight.run()
    assert ok is False
    assert "collect nothing" in "\n".join(lines)


async def test_development_on_live_mode_is_refused(monkeypatch):
    """⚠️ The worse direction: a laptop that can charge a real card."""
    monkeypatch.setattr(settings, "cashfree_mode", "production")
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    ok, lines = await preflight.run()
    assert ok is False
    assert "charge a real card" in "\n".join(lines)


async def test_the_secret_is_never_printed(monkeypatch):
    """⚠️ The failure it most often reports is "your credentials are wrong",
    which is exactly when somebody pastes a terminal into a ticket."""
    _raises(monkeypatch, cashfree.CashfreeError("authentication Failed"))
    _, lines = await preflight.run()
    text = "\n".join(lines)
    assert settings.cashfree_secret_key not in text
    assert settings.cashfree_webhook_secret not in text
    assert "…" in text


async def test_it_says_what_it_has_not_proven(monkeypatch):
    """A green check that implied more than it tested would be worse than none."""
    _raises(monkeypatch, cashfree.CashfreeError("order_id not found"))
    _, lines = await preflight.run()
    text = "\n".join(lines)
    assert "webhook secret" in text
    assert "a charge" in text
    assert "ENABLED on the account" in text
