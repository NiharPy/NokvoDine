"""Keeping development away from production.

⚠️ THE FAILURE BEING PREVENTED IS ONE LINE IN A FILE PEOPLE COPY. `DATABASE_URL`
lives in `.env`, `.env` moves between machines, and a laptop pointed at the
production database does not read from it — it ACTS on it. `app/main.py` starts
nine loops unconditionally and two write orders: the SLA sweeper auto-cancels
orders a restaurant has not acknowledged, the dispatcher books couriers and
spends the delivery wallet, the notifier messages real diners.

Two guards, tested here: the database says what it is and the process must
agree, and a non-production process may only message an allow-list.
"""

from __future__ import annotations

import pytest

from app.core import deployment
from app.core.config import settings
from app.core.deployment import WrongDeployment, verify

pytestmark = pytest.mark.asyncio


# ------------------------------------------------- the database's own identity


async def test_the_first_boot_claims_an_unclaimed_database(db, monkeypatch):
    """No manual step for a fresh database — a migration cannot know which
    environment it is being run against, so the first process to boot says."""
    monkeypatch.setattr(settings, "environment", "development")

    assert await verify(db) == "development"
    assert await deployment._stamped(db) == "development"  # noqa: SLF001


async def test_a_matching_process_starts(db, monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    await verify(db)

    assert await verify(db) == "production", "a second boot agrees"


async def test_a_development_process_refuses_a_production_database(
    db, monkeypatch
):
    """⚠️ THE ONE THAT MATTERS. This is the laptop pointed at the production
    database, and it must fail before `lifespan` starts a single loop."""
    monkeypatch.setattr(settings, "environment", "production")
    await verify(db)

    monkeypatch.setattr(settings, "environment", "development")
    with pytest.raises(WrongDeployment) as caught:
        await verify(db)

    message = str(caught.value)
    assert "REFUSING TO START" in message
    # ⚠️ NAMES BOTH SIDES. "Wrong environment" sends somebody hunting; "you are
    # development, it is production" is the whole diagnosis.
    assert "'development'" in message and "'production'" in message


async def test_it_refuses_in_the_other_direction_too(db, monkeypatch):
    """A production process pointed at a development database is a different
    mistake with the same cure — and would otherwise serve real restaurants
    from test data."""
    monkeypatch.setattr(settings, "environment", "development")
    await verify(db)

    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(WrongDeployment):
        await verify(db)


async def test_a_database_predating_the_check_is_not_an_outage(
    db, monkeypatch
):
    """⚠️ A MISSING TABLE READS AS UNCLAIMED. Refusing to boot because the
    `deployment` table does not exist yet would turn a safety check into an
    outage on the very deploy that introduces it."""
    from sqlalchemy import text

    await db.execute(text("DROP TABLE IF EXISTS deployment"))
    await db.commit()
    monkeypatch.setattr(settings, "environment", "production")

    assert await deployment._stamped(db) is None  # noqa: SLF001


async def test_re_stamping_is_possible_but_explicit(db, monkeypatch):
    """The escape hatch. A command somebody runs, never an env var — a
    `SKIP_CHECK=1` left in a copied `.env` would disarm the guard on whichever
    machine received it, which is the exact failure being prevented."""
    monkeypatch.setattr(settings, "environment", "production")
    await verify(db)

    await deployment.claim(db, "development")

    monkeypatch.setattr(settings, "environment", "development")
    assert await verify(db) == "development"


def test_there_is_no_environment_variable_that_skips_the_check():
    """⚠️ ASSERTED, BECAUSE IT WOULD BE A REASONABLE THING FOR SOMEBODY TO ADD.
    Any setting that disarms this from `.env` puts the guard back in the file
    that gets copied, and the guard exists because that file gets copied."""
    names = set(settings.model_fields)

    for tempting in (
        "skip_deployment_check",
        "allow_wrong_deployment",
        "force_environment",
        "ignore_deployment",
    ):
        assert tempting not in names


# ------------------------------------------------------- outbound in dev


def _payload(to: str) -> dict:
    return {"messaging_product": "whatsapp", "to": to, "type": "text"}


def test_production_never_consults_the_allow_list(monkeypatch):
    """⚠️ SHORT-CIRCUITS BEFORE READING IT, so an empty
    `DEV_ALLOWED_RECIPIENTS` can never mean "message nobody" on the deployment
    that must message everybody."""
    from app.channels.base import blocked_recipient

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "dev_allowed_recipients", [])

    assert blocked_recipient(_payload("919876500011")) is None


def test_development_blocks_a_number_not_on_the_list(monkeypatch):
    from app.channels.base import blocked_recipient

    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "dev_allowed_recipients", ["919812345678"])

    assert blocked_recipient(_payload("919876500011")) == "919876500011"


def test_development_still_reaches_your_own_phone(monkeypatch):
    """Testing has to keep working, or the guard gets removed."""
    from app.channels.base import blocked_recipient

    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "dev_allowed_recipients", ["919812345678"])

    assert blocked_recipient(_payload("919812345678")) is None


@pytest.mark.parametrize(
    "listed, sending",
    [
        ("+91 98123 45678", "919812345678"),
        ("919812345678", "+919812345678"),
    ],
)
def test_formatting_does_not_decide_whether_a_diner_is_messaged(
    monkeypatch, listed, sending
):
    """⚠️ COMPARED ON DIGITS. A guard that failed open because somebody wrote
    their own number with a `+` would be worse than no guard — it would be one
    people believed in."""
    from app.channels.base import blocked_recipient

    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "dev_allowed_recipients", [listed])

    assert blocked_recipient(_payload(sending)) is None


async def test_a_blocked_send_returns_cleanly_rather_than_raising(monkeypatch):
    """The notifier treats a raise as a delivery failure and retries forever.
    A blocked message is not a failure — it is a message that was never meant
    to leave this machine."""
    from app.channels.meta import MetaChannel

    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "dev_allowed_recipients", [])

    assert await MetaChannel("tok", "pnid").send(_payload("919876500011")) == ""
