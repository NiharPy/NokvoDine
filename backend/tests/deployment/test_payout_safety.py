"""The two gates between a Payouts credential and money moving by accident.

⚠️ `check_settings` HAD NO TESTS AT ALL, which is how the payout half of it came
to be missing. `app/core/config.py` says of `CASHFREE_PAYOUT_MODE` that it gets
"the same both-directions refusal `cashfree_mode` gets" — and it did not. The
comment described a guard nobody had written, and a comment is not a check.

Payouts is the worse of the two directions. A wrong `CASHFREE_MODE` charges a
card, which is visible to the person charged and reversible by them. A wrong
`CASHFREE_PAYOUT_MODE` either:

  * sends real money out of NOKVO's account from a laptop (production
    credentials, development process), which `app/payouts/service.py:release`
    calls the only function in the system that moves money to a third party and
    which nothing can recall; or

  * succeeds against the sandbox host in production, marks the batch released,
    stamps `split_at` on every order in it, and pays NOBODY — after which the
    debt is gone from `settlements._owed`, the only report that shows what a
    restaurant is still owed.

The second is the quiet one, and it is why the sandbox-in-production case is a
refusal rather than a warning.
"""

from __future__ import annotations

import pytest

from app.core import deployment
from app.core.config import settings
from app.core.deployment import UnsafeSettings, check_settings


@pytest.fixture(autouse=True)
def safe_baseline(monkeypatch):
    """A settings object that passes, so each test moves exactly one thing."""
    monkeypatch.setattr(settings, "environment", "development", raising=False)
    monkeypatch.setattr(settings, "cashfree_mode", "sandbox", raising=False)
    monkeypatch.setattr(settings, "cashfree_app_id", "", raising=False)
    monkeypatch.setattr(settings, "cashfree_payout_mode", "sandbox", raising=False)
    monkeypatch.setattr(settings, "cashfree_payout_client_id", "", raising=False)
    monkeypatch.setattr(settings, "cashfree_payout_client_secret", "", raising=False)
    monkeypatch.setattr(settings, "secret_key", "a-real-key", raising=False)
    yield


# ------------------------------------- production credentials, laptop process


def test_a_laptop_may_not_hold_production_payout_credentials(monkeypatch):
    """⚠️ THE IRREVERSIBLE DIRECTION. A development process that can send money
    to somebody's bank account is one stray test away from a transfer nobody
    authorised, and Cashfree has no undo."""
    monkeypatch.setattr(settings, "cashfree_payout_mode", "production")

    with pytest.raises(UnsafeSettings) as refused:
        check_settings()

    message = str(refused.value)
    assert "REFUSING TO START" in message
    assert "CASHFREE_PAYOUT_MODE" in message
    # The remedy has to be in the message: this is read by somebody who has
    # just made a dangerous mistake and is staring at a terminal.
    assert "CASHFREE_PAYOUT_MODE=sandbox" in message


def test_the_refusal_happens_before_the_production_gate(monkeypatch):
    """⚠️ CHECKED FOR A *DEVELOPMENT* PROCESS, which is the whole point.

    Everything else in `check_settings` asks "is production running with a
    development affordance" and returns early when the process is not
    production. This one is the other way round and must run first, or the
    dangerous case — a laptop with live credentials — is the exact case that
    exits early.
    """
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "cashfree_payout_mode", "production")

    with pytest.raises(UnsafeSettings):
        check_settings()


def test_sandbox_payouts_on_a_laptop_are_fine(monkeypatch):
    """The ordinary development case must stay silent, or the guard gets
    disabled by whoever is tired of it."""
    monkeypatch.setattr(settings, "cashfree_payout_mode", "sandbox")
    monkeypatch.setattr(settings, "cashfree_payout_client_id", "TEST_CLIENT")
    check_settings()


# ------------------------------------- sandbox credentials, production process


def test_sandbox_payouts_in_production_are_unsafe(monkeypatch):
    """⚠️ THE QUIET ONE. Nothing fails — the sandbox host answers, the batch is
    marked released, `split_at` is stamped, and the restaurant is left unpaid
    with the debt erased from the only report that would have shown it."""
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "cashfree_payout_mode", "sandbox")
    monkeypatch.setattr(settings, "cashfree_payout_client_id", "TEST_CLIENT")

    problems = deployment._unsafe(settings)
    assert any("CASHFREE_PAYOUT_MODE" in p for p in problems), problems


def test_no_payout_credential_in_production_is_not_a_problem(monkeypatch):
    """⚠️ UNSET IS INERT, NOT BROKEN, and must not block a boot.

    A deployment with no Payouts credentials still builds batches and still
    shows what every restaurant is owed — README §138's rule that the report
    must never go dark. Refusing to start over it would take the whole product
    down to protect a feature nobody had switched on.
    """
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "cashfree_payout_mode", "sandbox")
    monkeypatch.setattr(settings, "cashfree_payout_client_id", "")

    problems = deployment._unsafe(settings)
    assert not any("CASHFREE_PAYOUT_MODE" in p for p in problems), problems


def test_production_payouts_in_production_are_fine(monkeypatch):
    """The configuration this whole setup is aiming at."""
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "cashfree_payout_mode", "production")
    monkeypatch.setattr(settings, "cashfree_payout_client_id", "LIVE_CLIENT")

    problems = deployment._unsafe(settings)
    assert not any("CASHFREE_PAYOUT" in p for p in problems), problems


# ------------------------------------------ the payments guard it was modelled on


def test_the_payments_guard_still_holds(monkeypatch):
    """Covered here because it had no test either, and because these two are
    now one mechanism with two directions — a change to either should have to
    look at both."""
    monkeypatch.setattr(settings, "cashfree_mode", "production")
    with pytest.raises(UnsafeSettings) as refused:
        check_settings()
    assert "CASHFREE_MODE" in str(refused.value)

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "cashfree_mode", "sandbox")
    monkeypatch.setattr(settings, "cashfree_app_id", "TEST_APP")
    assert any("CASHFREE_MODE" in p for p in deployment._unsafe(settings))
