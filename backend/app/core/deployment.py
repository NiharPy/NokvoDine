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


async def claim(db: AsyncSession, environment: str) -> None:
    """Re-stamp a database. The awkward escape hatch; see the module docstring."""
    await db.execute(text("DELETE FROM deployment"))
    db.add(Deployment(id=1, environment=environment))
    await db.commit()
    log.warning("this database is now stamped '%s'", environment)
