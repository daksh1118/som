"""PostgreSQL integration fixtures.

Tests here need ``SOM_TEST_DATABASE_URL`` (e.g.
``postgresql+asyncpg://som:som@localhost:5432/som_test``) pointing at a disposable
database. Each test session drops and recreates the ``kb`` schema via Alembic.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from tests.conftest import REPO

DB_URL = os.environ.get("SOM_TEST_DATABASE_URL")

pytestmark = pytest.mark.integration


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    skip = pytest.mark.skip(reason="SOM_TEST_DATABASE_URL not set")
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)
            if not DB_URL:
                item.add_marker(skip)


def _alembic_config() -> Config:
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "migrations"))
    cfg.attributes["database_url"] = DB_URL
    if os.environ.get("SOM_TEST_SKIP_TRGM") == "1":  # embedded PG without contrib (local only; CI never sets it)
        cfg.cmd_opts = argparse.Namespace(x=["trgm=skip"])
    return cfg


@pytest.fixture(scope="session")
def migrated() -> Iterator[None]:
    assert DB_URL
    import asyncio  # noqa: PLC0415

    from sqlalchemy import text  # noqa: PLC0415

    async def _reset() -> None:
        engine = create_async_engine(DB_URL)
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS app CASCADE"))
            await conn.execute(text("DROP SCHEMA IF EXISTS kb CASCADE"))
            await conn.execute(text("DROP TABLE IF EXISTS public.alembic_version"))
        await engine.dispose()

    asyncio.run(_reset())
    command.upgrade(_alembic_config(), "head")
    yield


@pytest.fixture
async def engine(migrated: None) -> AsyncIterator[AsyncEngine]:
    assert DB_URL
    eng = create_async_engine(DB_URL)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session whose outer transaction is always rolled back (tests stay isolated)."""
    async with engine.connect() as conn:
        trans = await conn.begin()
        factory = async_sessionmaker(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        async with factory() as s:
            yield s
        await trans.rollback()
