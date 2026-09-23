"""Async SQLAlchemy engine, session factory, and declarative base."""

from datetime import UTC, datetime
from collections.abc import AsyncIterator

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

# Portable JSON. Renders JSONB on Postgres — byte-for-byte the same DDL the
# models emitted before, so this introduces no migration — and plain JSON
# everywhere else.
#
# The point is testability, not portability for its own sake: the offline suite
# has no database at all today, and cart logic cannot be tested honestly
# without one. `postgresql.JSONB` has no SQLite compilation, so declaring it
# directly made every model unusable outside Postgres and pushed cart tests
# towards mocking the executor — exactly what must not be mocked.
JSONColumn = JSON().with_variant(JSONB(), "postgresql")


def VectorColumn(dim: int):
    """pgvector `VECTOR(dim)` on Postgres, plain JSON on SQLite.

    Same motive as `JSONColumn`, and the same one that made
    `tests/cart/conftest.py` exclude `exemplar_vectors` from `create_all`:
    pgvector's type has no SQLite compilation, so a model that declares it
    directly cannot be created in the offline suite at all.

    That exclusion was tolerable for the router index, which no offline test
    touches. It is not tolerable for the taste graph, whose most important
    test — that a profile built at one restaurant leaks nothing at another —
    must run on every commit, not only when someone has Postgres to hand.

    The SQLite side is storage only. Similarity search still requires
    Postgres, which is where it runs.
    """
    from pgvector.sqlalchemy import Vector

    return Vector(dim).with_variant(JSON(), "sqlite")


# asyncpg's own timeouts, and only for Postgres — aiosqlite takes a `timeout`
# too but means something entirely different by it (how long to wait on a file
# lock), so passing it there would be a silent mistranslation.
#
# Without these, an unreachable database does not fail: it HANGS. With DNS
# down, `pool_pre_ping` opens a new connection, waits on a socket that will
# never answer, and the request behind it waits forever. Every caller inherits
# that — the discovery search hung past 25s and the type-ahead simply stopped
# responding, with no error anywhere to say why.
_ASYNCPG_TIMEOUTS = (
    {"timeout": 5.0, "command_timeout": 15.0}
    if settings.database_url.startswith("postgresql")
    else {}
)

engine = create_async_engine(
    settings.database_url,
    echo=False,
    future=True,
    connect_args=_ASYNCPG_TIMEOUTS,
    # Azure Postgres closes idle connections server-side, so a pooled connection
    # can be dead by the time it is handed out. Without pre-ping the first
    # statement fails with "connection is closed" — harmless for a request that
    # retries, noisy and confusing for the outbox relay, which polls forever and
    # was hitting it on the first idle gap.
    pool_pre_ping=True,
    # Recycle ahead of the server's own timeout so most connections are replaced
    # proactively rather than discovered dead.
    pool_recycle=1800,
)

SessionLocal = async_sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


def get_sessionmaker() -> "async_sessionmaker[AsyncSession]":
    """The factory itself, for a handler that must NOT hold one session open.

    ⚠️ FOR LONG-LIVED RESPONSES ONLY, AND IT IS NOT A STYLE CHOICE. A dependency
    that yields (`get_session` above) is closed when the response FINISHES, and
    a Server-Sent Events stream finishes when the diner closes the tab — which
    for a tracking page is forty minutes later. Taking `get_session` there pins
    one pooled connection per open phone, and the pool is the first thing to run
    out. Handlers that stream take this instead and open a session per tick,
    holding a connection for the milliseconds a query needs.

    It is a dependency rather than a direct `SessionLocal` import so that tests
    can still substitute a database: overriding `get_session` alone would leave
    a streaming route talking to the real engine.
    """
    return SessionLocal


# There is deliberately no create_all() here any more. The schema is owned by
# Alembic (`alembic upgrade head`). Letting the app create tables on boot means
# two sources of truth, and the one that runs first silently wins.


def as_utc(value: "datetime | None") -> "datetime | None":
    """Make a stored timestamp safe to compare against `datetime.now(UTC)`.

    ⚠️ THIS EXISTS BECAUSE THE SAME BUG HAS NOW LANDED THREE TIMES, and each
    time it looked like a different bug. `DateTime(timezone=True)` describes the
    COLUMN, not what the driver hands back: asyncpg returns aware datetimes and
    SQLite — which has no timezone type at all — returns naive ones. Comparing a
    naive value against an aware `now` raises `TypeError`, so the failure is:

        * invisible in development against Postgres,
        * a 500 on whatever path did the comparison,
        * and reproducible only under the driver nobody was looking at.

    `app/discovery/market.py` hit it and moved the comparison into SQL.
    `mfa.in_grace` hit it on the sign-in path. `TermsAcceptance.live` hit it on
    the acceptance path. Three fixes in three places is how a fourth gets
    written, so it is one function now.

    Everything this system stores is written as UTC, so a naive value IS UTC —
    it has simply lost the label. Attaching it back is a correction, not a
    guess.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
