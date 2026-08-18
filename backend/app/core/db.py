"""Async SQLAlchemy engine, session factory, and declarative base."""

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


engine = create_async_engine(
    settings.database_url,
    echo=False,
    future=True,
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


# There is deliberately no create_all() here any more. The schema is owned by
# Alembic (`alembic upgrade head`). Letting the app create tables on boot means
# two sources of truth, and the one that runs first silently wins.
