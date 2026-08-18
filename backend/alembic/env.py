"""Alembic environment.

The database URL comes from `app.core.config.settings`, not from alembic.ini,
so migrations and the running app can never disagree about which database they
are pointed at. Set DATABASE_URL in the environment (pull it from Key Vault —
see README §14).
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import settings
from app.core.db import Base

# Importing the models package registers every mapper on Base.metadata.
# Without it, autogenerate cheerfully produces an empty migration.
import app.models  # noqa: F401  (side-effecting import, keep it)

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def render_item(type_, obj, autogen_context):
    """Add the import for any project-defined type autogenerate renders.

    Alembic writes a custom type as its fully-qualified repr —
    `app.models.outbox.GUID()` — but does not add the import, so the migration
    raises NameError the moment it runs. The pgvector VECTOR type hit this
    before; this makes it structural rather than something to remember.
    """
    if type_ == "type":
        module = type(obj).__module__
        if module.startswith("app."):
            autogen_context.imports.add(f"import {module}")
    return False  # False = fall back to alembic's default rendering




def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
