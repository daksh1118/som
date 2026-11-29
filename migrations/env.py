"""Alembic environment (async engine; URL from service settings)."""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from knowledge_base.models import KBBase
from services.agent_api.db_models import AppBase
from services.common.config import get_settings

config = context.config
target_metadata = [KBBase.metadata, AppBase.metadata]


def _url() -> str:
    override = config.attributes.get("database_url")
    return str(override) if override else get_settings().database.url.get_secret_value()


def run_migrations_offline() -> None:
    """Render SQL without a database (``alembic upgrade head --sql``)."""
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      include_schemas=True, version_table_schema="public")
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata,
                      include_schemas=True, version_table_schema="public")
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Apply migrations against the live database."""
    engine = create_async_engine(_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
