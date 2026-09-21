"""Which deployment this database belongs to, and refusing to be the wrong one.

⚠️ THE FAILURE THIS PREVENTS IS ONE LINE IN A FILE PEOPLE COPY. `DATABASE_URL`
is a string in `.env`, and `.env` gets copied between machines constantly. A
laptop pointed at the production database does not read from it — it ACTS on it,
because `app/main.py` starts nine background loops unconditionally and two of
them write orders:

    SLASweeper          auto-cancels orders the restaurant never acknowledged
    DeliveryDispatcher  books couriers, spends the delivery wallet
    Notifier            sends WhatsApp messages to real diners
    WalletWarner        messages real restaurant owners

All of that within seconds of `uvicorn` starting, with no error, because until
now nothing in this application knew which environment it was.

⚠️ SO THE DATABASE ITSELF CARRIES THE ANSWER, NOT THE ENVIRONMENT. A convention
("always set ENVIRONMENT correctly") fails exactly when someone is in a hurry,
which is when this mistake gets made. A stamp inside the database cannot be
defeated by copying a file, because the thing being copied is not where the
truth lives.

HOW IT WORKS

    empty database   -> the first process to boot CLAIMS it, writing its own
                        environment. No manual step, no migration to remember.
    stamped database -> every later boot must AGREE with the stamp, or refuse
                        to start at all.

⚠️ REFUSES RATHER THAN WARNS. A warning is what people scroll past at 2am. The
process exits before `lifespan` starts a single loop, which is the only moment
at which refusing still costs nothing.

THE ESCAPE HATCH IS DELIBERATELY AWKWARD. Re-stamping a database is
`python -m app.deployment --claim production`, run by hand, by somebody who has
read this file. There is no environment variable that skips the check, because
an override that can be set in `.env` reintroduces the exact failure the check
exists for.
"""

from __future__ import annotations

import logging

from sqlalchemy import String, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import settings
from app.core.db import Base

log = logging.getLogger("nokvo.deployment")


class Deployment(Base):
    """One row, naming the environment this database serves.

    ⚠️ SINGLETON BY PRIMARY KEY. `id` is fixed at 1 and nothing writes another
    value, so a second row is impossible rather than merely unexpected — two
    rows would make "what is this database" a question with two answers.
    """

    __tablename__ = "deployment"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    environment: Mapped[str] = mapped_column(String(16))


class WrongDeployment(RuntimeError):
    """This process is not the one this database belongs to."""


async def _stamped(db: AsyncSession) -> str | None:
    """What the database says it is, or None when nothing has claimed it.

    ⚠️ TOLERATES THE TABLE NOT EXISTING. A database migrated before this feature
    shipped has no `deployment` table, and refusing to boot on that would turn a
    safety check into an outage on the deploy that introduces it. A missing
    table reads as unclaimed, and the next boot stamps it.
    """
    try:
        return await db.scalar(
            select(Deployment.environment).where(Deployment.id == 1)
        )
    except Exception:  # noqa: BLE001 — an absent table is not a failure here
        await db.rollback()
        return None


async def verify(db: AsyncSession) -> str:
    """Check this process against the database, or raise. Claims if unclaimed.

    Returns the environment both agree on.
    """
    stamped = await _stamped(db)
    mine = settings.environment

    if stamped is None:
        db.add(Deployment(id=1, environment=mine))
        await db.commit()
        log.info("claimed this database for '%s'", mine)
        return mine

    if stamped != mine:
        raise WrongDeployment(
            "\n"
            "\n  REFUSING TO START"
            f"\n  This process is configured as '{mine}' but the database"
            f"\n  identifies as '{stamped}'."
            "\n"
            "\n  Nothing has been read or written. If this is a mistake, set"
            "\n  ENVIRONMENT correctly or point DATABASE_URL somewhere else."
            "\n"
            "\n  app/core/deployment.py explains why this is fatal rather than"
            "\n  a warning."
            "\n"
        )

    return stamped


class UnsafeSettings(RuntimeError):
    """A development-only affordance is switched on in production."""


#: Settings that are ordinary in development and dangerous in production.
#:
#: ⚠️ EACH ONE ALREADY CARRIES A COMMENT SAYING SO, AND A COMMENT HAS NEVER
#: STOPPED A DEPLOY. `allow_unsigned_webhooks` says "must never be set anywhere
#: Meta or Gupshup can reach"; `pidge_topup_url` said it was unverified and
#: shipped to restaurants as a 404 for weeks (§112). The difference between a
#: warning and a guard is whether anything fails when it is ignored.
#:
#: The bar for adding a row here: could this be true in production without
#: anybody noticing, and would it be bad? Both, or leave it out — a boot check
#: that cries wolf gets an `|| true` in front of it.
def _unsafe(settings) -> list[str]:
    problems: list[str] = []

    if settings.is_production and (
        settings.cashfree_mode != "production"
        or not settings.cashfree_app_id
        or not settings.cashfree_secret_key
        or not settings.cashfree_webhook_secret
    ):
        problems.append(
            "Production subscriptions require CASHFREE_MODE=production and "
            "complete Cashfree credentials."
        )

    if settings.allow_unsigned_webhooks:
        problems.append(
            "ALLOW_UNSIGNED_WEBHOOKS is on. Meta's X-Hub-Signature-256 would "
            "not be checked, so anyone who knows the URL could post orders and "
            "messages as any restaurant."
        )

    if "fake" in settings.delivery_providers_enabled:
        # It reaches nothing without a `CourierAccount` row of its own, so this
        # is depth rather than a live hole — but it is ONE ROW of depth, and
        # what it buys is an order marked booked that no rider is coming for.
        # A delivery that fails loudly is recoverable; one that succeeds on
        # paper is found by the diner.
        problems.append(
            "'fake' is in DELIVERY_PROVIDERS_ENABLED. It books nothing and "
            "reports success, which is worse than failing."
        )

    if settings.cashfree_mode != "production" and settings.cashfree_app_id:
        # ⚠️ A REAL RESTAURANT THROUGH A SANDBOX CHECKOUT. The owner completes a
        # payment that never happened, the mandate registers against
        # `sandbox.cashfree.com`, and every debit for the next twelve months
        # silently collects nothing. This is the failure the deleted
        # `billing/plans.py` existed to catch — a test credential in production
        # — and the reason it can be fatal is that answering it needs no network
        # call. The gateway changed in §131; the trap did not.
        problems.append(
            "CASHFREE_MODE is 'sandbox' with CASHFREE_APP_ID set. Mandates "
            "would register against sandbox.cashfree.com and collect no money, "
            "which looks exactly like success to the restaurant."
        )

    if settings.payu_mode != "live" and settings.payu_key:
        problems.append(
            "PAYU_MODE is 'test' with PAYU_KEY set. New subscription mandates "
            "would be registered on PayU's test gateway."
        )

    if settings.cashfree_payout_mode != "production" and (
        settings.cashfree_payout_client_id
    ):
        # ⚠️ THE MIRROR OF THE CHECK ABOVE, FOR THE OTHER DIRECTION OF MONEY.
        # Sandbox Payouts credentials in production do not fail — they succeed
        # against `payout-gamma.cashfree.com` and pay NOBODY, while the batch is
        # marked released and `split_at` is stamped on every order in it. The
        # debt then vanishes from `settlements._owed`, which is the only report
        # that shows what a restaurant is still due. A restaurant is left unpaid
        # with nothing anywhere saying so.
        problems.append(
            "CASHFREE_PAYOUT_MODE is not 'production' with "
            "CASHFREE_PAYOUT_CLIENT_ID set. Transfers would go to the sandbox "
            "host, be marked released, and pay no restaurant anything."
        )

    if not settings.secret_key:
        # Generated per process when unset — so every replica signs with a
        # different key and every restart invalidates every session.
        problems.append(
            "SECRET_KEY is unset. Session cookies would be signed with a "
            "per-process key that no other replica or restart can verify."
        )

    return problems


def check_settings() -> None:
    """Refuse to start production with a development affordance switched on.

    Called from the lifespan beside `verify`, and fatal for the same reason:
    every one of these is silent. Nothing fails, nothing alerts, and the first
    evidence is a forged order or a delivery nobody made.
    """
    # ⚠️ CHECKED BEFORE THE PRODUCTION GATE, BECAUSE THIS ONE IS THE WRONG WAY
    # ROUND AND IS WORSE. Everything else here is "production with a
    # development affordance"; a production Cashfree credential on a laptop is
    # a DEVELOPMENT process that can charge a real card. A test run, a stray
    # pytest, or one wizard click debits somebody ₹7,500 and registers a
    # twelve-month mandate against them. Nothing about that is recoverable from
    # this side.
    if not settings.is_production and settings.cashfree_mode == "production":
        raise UnsafeSettings(
            "\n"
            "\n  REFUSING TO START"
            "\n  CASHFREE_MODE is 'production' on a process configured as"
            "\n  'development'. This process could charge a real card and"
            "\n  register a real twelve-month mandate against a real owner."
            "\n"
            "\n  Nothing has been read or written. Set CASHFREE_MODE=sandbox,"
            "\n  or run"
            "\n  this process with ENVIRONMENT=production if that is what it is."
            "\n"
        )

    if not settings.is_production and settings.payu_mode == "live":
        raise UnsafeSettings(
            "\n  REFUSING TO START\n  PAYU_MODE is 'live' on a development process. "
            "This process could register a real mandate.\n"
        )

    # ⚠️ THE SAME ARGUMENT AS CASHFREE_MODE ABOVE, ONE STEP WORSE. That one is
    # a development process that can CHARGE a card. This is a development
    # process that can SEND money out to a third party's bank account — the
    # only irreversible direction, and the one `app/payouts/service.py:release`
    # calls "THE ONLY FUNCTION IN THIS SYSTEM THAT MOVES MONEY TO A THIRD
    # PARTY". A stray test against a real credential is a transfer nobody
    # authorised and nobody can recall.
    if not settings.is_production and settings.cashfree_payout_mode == "production":
        raise UnsafeSettings(
            "\n"
            "\n  REFUSING TO START"
            "\n  CASHFREE_PAYOUT_MODE is 'production' on a process configured"
            "\n  as 'development'. This process could send real money to a"
            "\n  real bank account, and a completed transfer cannot be undone."
            "\n"
            "\n  Nothing has been read or written. Set"
            "\n  CASHFREE_PAYOUT_MODE=sandbox, or run this process with"
            "\n  ENVIRONMENT=production if that is what it is."
            "\n"
        )

    if not settings.is_production:
        return
    problems = _unsafe(settings)
    if not problems:
        return
    listed = "".join(f"\n    - {problem}" for problem in problems)
    raise UnsafeSettings(
        "\n"
        "\n  REFUSING TO START"
        "\n  This process is configured as 'production' with development-only"
        f"\n  settings enabled:{listed}"
        "\n"
        "\n  Nothing has been read or written. Fix the setting, or run this"
        "\n  process with ENVIRONMENT=development."
        "\n"
    )


async def claim(db: AsyncSession, environment: str) -> None:
    """Re-stamp a database. The awkward escape hatch; see the module docstring."""
    await db.execute(text("DELETE FROM deployment"))
    db.add(Deployment(id=1, environment=environment))
    await db.commit()
    log.warning("this database is now stamped '%s'", environment)
