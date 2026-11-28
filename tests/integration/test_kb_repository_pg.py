"""KB release lifecycle against a real PostgreSQL 16 (needs SOM_TEST_DATABASE_URL)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from knowledge_base.domain import KBBundle, ReleaseStatus
from knowledge_base.memory import InMemoryKB
from knowledge_base.registry import KBRegistry, ReleaseWatcher
from knowledge_base.repository import GateResult, KBReleaseRepository
from services.common.auth import Principal, Role
from services.common.errors import (
    ApprovalRequiredError,
    ConflictError,
    KBIntegrityError,
    KBReleaseStateError,
    NotFoundError,
)

ADMIN = Principal(user_id="admin-1", tenant_id="kb", roles=frozenset({Role.ADMIN}))
PHARMACIST = Principal(user_id="pharm-1", tenant_id="kb", roles=frozenset({Role.PHARMACIST}))
DOCTOR = Principal(user_id="doc-1", tenant_id="kb", roles=frozenset({Role.DOCTOR}))
repo = KBReleaseRepository(allow_synthetic=True)


class _Gate:
    def __init__(self, name: str, passed: bool) -> None:
        self.name = name
        self.passed = passed

    def __call__(self, bundle: KBBundle) -> GateResult:
        return GateResult(self.name, self.passed, f"checked {bundle.manifest.version}")


async def test_import_roundtrip_preserves_checksum(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    loaded = await repo.load_bundle(session, rid)
    assert loaded.checksum == bundle.checksum
    assert loaded.manifest == bundle.manifest
    # Same rows (DB returns NUMERIC with scale 6, so compare canonical forms, not raw Decimals).
    from knowledge_base.bundle import canonical_payload  # noqa: PLC0415
    from services.common.hashing import canonical_json  # noqa: PLC0415

    assert canonical_json(canonical_payload(loaded.manifest, loaded.content)) == canonical_json(
        canonical_payload(bundle.manifest, bundle.content)
    )
    summary = await repo.get(session, rid)
    assert summary.status is ReleaseStatus.DRAFT
    assert summary.imported_by == "admin-1"


async def test_duplicate_version_rejected(session: AsyncSession, bundle: KBBundle) -> None:
    await repo.import_bundle(session, bundle, ADMIN)
    with pytest.raises(ConflictError):
        await repo.import_bundle(session, bundle, ADMIN)


async def test_doctor_cannot_import(session: AsyncSession, bundle: KBBundle) -> None:
    with pytest.raises(ApprovalRequiredError):
        await repo.import_bundle(session, bundle, DOCTOR)


async def test_activation_rules(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    with pytest.raises(ApprovalRequiredError, match="pharmacist"):
        await repo.activate(session, rid, ADMIN, gates=[])
    self_approver = Principal(user_id="admin-1", tenant_id="kb", roles=frozenset({Role.PHARMACIST}))
    with pytest.raises(ApprovalRequiredError, match="different person"):
        await repo.activate(session, rid, self_approver, gates=[])
    with pytest.raises(KBIntegrityError, match="gates"):
        await repo.activate(session, rid, PHARMACIST, gates=[_Gate("golden", passed=False)])
    assert (await repo.get(session, rid)).status is ReleaseStatus.DRAFT

    results = await repo.activate(session, rid, PHARMACIST, gates=[_Gate("golden", passed=True)])
    assert [r.passed for r in results] == [True]
    assert await repo.active_release_id(session) == rid
    with pytest.raises(KBReleaseStateError):
        await repo.activate(session, rid, PHARMACIST, gates=[])


async def test_synthetic_activation_blocked_when_disallowed(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    strict = KBReleaseRepository(allow_synthetic=False)
    with pytest.raises(KBReleaseStateError, match="Synthetic"):
        await strict.activate(session, rid, PHARMACIST, gates=[])


async def test_activation_retires_previous(session: AsyncSession, bundle: KBBundle) -> None:
    r1 = await repo.import_bundle(session, bundle, ADMIN)
    await repo.activate(session, r1, PHARMACIST, gates=[])
    b2 = bundle.model_copy(update={"manifest": bundle.manifest.model_copy(update={"version": "0.1.1-synthetic"})})
    from knowledge_base.bundle import build_bundle  # noqa: PLC0415

    b2 = build_bundle(b2.manifest, b2.content)
    r2 = await repo.import_bundle(session, b2, ADMIN)
    await repo.activate(session, r2, PHARMACIST, gates=[])
    assert (await repo.get(session, r1)).status is ReleaseStatus.RETIRED
    assert await repo.active_release_id(session) == r2
    assert len(await repo.list_releases(session)) >= 2


async def test_retire(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    with pytest.raises(ApprovalRequiredError):
        await repo.retire(session, rid, DOCTOR)
    await repo.retire(session, rid, ADMIN)
    with pytest.raises(KBReleaseStateError):
        await repo.retire(session, rid, ADMIN)


async def test_unknown_release(session: AsyncSession) -> None:
    for call in (repo.get(session, uuid.uuid4()), repo.load_bundle(session, uuid.uuid4())):
        with pytest.raises(NotFoundError):
            await call
    with pytest.raises(NotFoundError):
        await repo.activate(session, uuid.uuid4(), PHARMACIST, gates=[])
    with pytest.raises(NotFoundError):
        await repo.retire(session, uuid.uuid4(), ADMIN)


# ------------------------------------------------------------------ database-enforced immutability

@pytest.mark.parametrize("sql", [
    "UPDATE kb.interaction SET severity = 'minor' WHERE release_id = :rid",
    "DELETE FROM kb.ingredient WHERE release_id = :rid",
    "UPDATE kb.release SET checksum = repeat('0', 64) WHERE id = :rid",
    "UPDATE kb.release SET status = 'draft' WHERE id = :rid",
    "DELETE FROM kb.release WHERE id = :rid",
    "INSERT INTO kb.ingredient (release_id, id, name) VALUES (:rid, 'ing.late', 'late')",
])
async def test_triggers_block_mutation_of_active_release(session: AsyncSession, bundle: KBBundle, sql: str) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    await repo.activate(session, rid, PHARMACIST, gates=[])
    with pytest.raises((DBAPIError, IntegrityError)):
        async with session.begin_nested():
            await session.execute(text(sql), {"rid": rid})


async def test_content_update_blocked_even_for_drafts(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    with pytest.raises(DBAPIError):
        async with session.begin_nested():
            await session.execute(text("UPDATE kb.product SET brand_name = 'x' WHERE release_id = :rid"), {"rid": rid})


async def test_single_active_release_enforced_by_index(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    await repo.activate(session, rid, PHARMACIST, gates=[])
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            await session.execute(text(
                "INSERT INTO kb.release (id, version, source_name, source_version, synthetic, label, description,"
                " checksum, status, imported_by, approved_by) VALUES (gen_random_uuid(), '9.9.9', 's', '1', true,"
                " 'SYNTHETIC', '', repeat('a', 64), 'active', 'a', 'b')"))


# ------------------------------------------------------------------ hot reload from DB

async def test_watcher_hot_reloads_from_database(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await repo.import_bundle(session, bundle, ADMIN)
    registry = KBRegistry(allow_synthetic=True)

    async def build(release_id: uuid.UUID) -> InMemoryKB:
        return InMemoryKB.from_bundle(await repo.load_bundle(session, release_id), str(release_id))

    watcher = ReleaseWatcher(registry, lambda: repo.active_release_id(session), build, poll_seconds=0.01)
    assert await watcher.refresh_once() is False
    await repo.activate(session, rid, PHARMACIST, gates=[])
    assert await watcher.refresh_once() is True
    assert registry.current().info.checksum == bundle.checksum
    assert registry.current().interactions("ing.aspirin", "ing.warfarin")
