"""Migrated schema must match the ORM models (needs SOM_TEST_DATABASE_URL)."""

from __future__ import annotations

from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from knowledge_base.models import KBBase
from services.agent_api.db_models import AppBase

# Created only in the migration: models can't express a gin opclass on lower(brand_name).
MIGRATION_ONLY = {"ix_product_brand_trgm"}


def _include_name(name: str | None, type_: str, _parent: Any) -> bool:
    if type_ == "schema":
        return name in ("kb", "app")
    return name not in MIGRATION_ONLY


def _diff(conn: Connection) -> list[Any]:
    ctx = MigrationContext.configure(
        conn, opts={"include_schemas": True, "compare_type": True, "include_name": _include_name}
    )
    return list(compare_metadata(ctx, [KBBase.metadata, AppBase.metadata]))  # type: ignore[arg-type]


async def test_no_drift_between_migration_and_models(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        diffs = await conn.run_sync(_diff)
    assert diffs == []
