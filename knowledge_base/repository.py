"""Persistence and lifecycle of KB releases in PostgreSQL.

Lifecycle::

    import_bundle  → draft   (content rows inserted, checksum stored)
    activate       → active  (pharmacist ≠ importer, all gates pass; previous active → retired)
    retire         → retired

The database is the authority on immutability (triggers in migration 0001). This module
adds the rules that need application context: who may approve, gate results, and whether
synthetic content is allowed.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from knowledge_base.bundle import canonical_payload, verify_bundle
from knowledge_base.domain import CONTENT_TABLES, KBBundle, KBContent, ReleaseManifest, ReleaseStatus
from knowledge_base.models import CONTENT_ROWS, ReleaseRow
from services.common.auth import Principal, Role
from services.common.errors import (
    ActivationGatesFailedError,
    ApprovalRequiredError,
    ConflictError,
    KBReleaseStateError,
    NotFoundError,
)
from services.common.hashing import canonical_json

_ROW_ONLY_COLUMNS = frozenset({"release_id", "seq"})


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class GateResult:
    """Outcome of one activation gate (e.g. the golden clinical suite)."""

    gate: str
    passed: bool
    detail: str


class ActivationGate(Protocol):
    """A check that must pass before a release may become active."""

    name: str

    def __call__(self, bundle: KBBundle) -> GateResult:
        """Evaluate the gate against the candidate release."""
        ...


@dataclass(frozen=True, slots=True)
class ReleaseSummary:
    """Non-content view of a release row."""

    id: uuid.UUID
    version: str
    status: ReleaseStatus
    checksum: str
    synthetic: bool
    imported_by: str
    approved_by: str | None
    source_name: str = ""
    source_version: str = ""
    loaded_at: dt.datetime | None = None
    activated_at: dt.datetime | None = None
    retired_at: dt.datetime | None = None
    #: Last activation-gate evaluation (``{}`` until an activation is attempted).
    gate_results: dict[str, Any] | None = None


def _summary(row: ReleaseRow) -> ReleaseSummary:
    return ReleaseSummary(
        id=row.id,
        version=row.version,
        status=ReleaseStatus(row.status),
        checksum=row.checksum,
        synthetic=row.synthetic,
        imported_by=row.imported_by,
        approved_by=row.approved_by,
        source_name=row.source_name,
        source_version=row.source_version,
        loaded_at=row.loaded_at,
        activated_at=row.activated_at,
        retired_at=row.retired_at,
        gate_results=dict(row.gate_results or {}),
    )


class KBReleaseRepository:
    """Async repository for ``kb.release`` and its content tables."""

    def __init__(self, *, allow_synthetic: bool, clock: Callable[[], dt.datetime] = _utcnow) -> None:
        self._allow_synthetic = allow_synthetic
        self._clock = clock

    # ------------------------------------------------------------------ import

    async def import_bundle(self, session: AsyncSession, bundle: KBBundle, imported_by: Principal) -> uuid.UUID:
        """Insert ``bundle`` as a new draft release; return its id.

        Raises:
            ApprovalRequiredError: importer is not an admin or pharmacist.
            ConflictError: the version already exists.
            KBIntegrityError: the bundle fails re-verification.
        """
        if not imported_by.roles & {Role.ADMIN, Role.PHARMACIST}:
            raise ApprovalRequiredError("Only admins or pharmacists may import KB releases.")
        verify_bundle(bundle)
        existing = await session.scalar(select(ReleaseRow.id).where(ReleaseRow.version == bundle.manifest.version))
        if existing is not None:
            raise ConflictError("A KB release with this version already exists.", version=bundle.manifest.version)

        m = bundle.manifest
        release_id = uuid.uuid4()
        session.add(
            ReleaseRow(
                id=release_id,
                version=m.version,
                source_name=m.source_name,
                source_version=m.source_version,
                synthetic=m.synthetic,
                label=m.label,
                description=m.description,
                checksum=bundle.checksum,
                status=ReleaseStatus.DRAFT.value,
                imported_by=imported_by.user_id,
                gate_results={},
            )
        )
        await session.flush()

        # Insert in canonical order, so the renal_rule ``seq`` values are deterministic too.
        canonical = canonical_payload(bundle.manifest, bundle.content)["content"]
        for table, row_cls in CONTENT_ROWS.items():
            rows: list[dict[str, Any]] = canonical[table]
            if not rows:
                continue
            values = []
            for seq, row in enumerate(rows, start=1):
                data = {**row, "release_id": release_id}
                if table == "renal_rules":
                    data["seq"] = seq
                if table == "ingredients":
                    data["synonyms"] = list(data["synonyms"])
                if table == "criteria_rules":
                    # JSONB can't hold Decimal: use the canonical JSON form (Decimals → exact strings),
                    # which is also what the checksum covers, so the round-trip is checksum-stable.
                    data["logic_json"] = json.loads(canonical_json(data["logic_json"]))
                values.append(data)
            await session.execute(insert(row_cls), values)  # ORM bulk INSERT
        await session.flush()
        return release_id

    # ------------------------------------------------------------------ read

    async def get(self, session: AsyncSession, release_id: uuid.UUID) -> ReleaseSummary:
        """Return the release summary or raise :class:`NotFoundError`."""
        row = await session.get(ReleaseRow, release_id)
        if row is None:
            raise NotFoundError("KB release not found.", release_id=str(release_id))
        return _summary(row)

    async def list_releases(self, session: AsyncSession) -> Sequence[ReleaseSummary]:
        """All releases, newest first."""
        rows = (await session.scalars(select(ReleaseRow).order_by(ReleaseRow.loaded_at.desc()))).all()
        return [_summary(r) for r in rows]

    async def active_release_id(self, session: AsyncSession) -> uuid.UUID | None:
        """Id of the single active release, or None."""
        return await session.scalar(select(ReleaseRow.id).where(ReleaseRow.status == ReleaseStatus.ACTIVE.value))

    async def load_bundle(self, session: AsyncSession, release_id: uuid.UUID) -> KBBundle:
        """Rebuild the bundle from the database and verify it against the stored checksum.

        Raises:
            NotFoundError: unknown release.
            KBIntegrityError: rows no longer hash to the stored checksum.
        """
        row = await session.get(ReleaseRow, release_id)
        if row is None:
            raise NotFoundError("KB release not found.", release_id=str(release_id))
        manifest = ReleaseManifest(
            version=row.version,
            source_name=row.source_name,
            source_version=row.source_version,
            synthetic=row.synthetic,
            label=row.label,
            description=row.description,
        )
        content: dict[str, list[dict[str, Any]]] = {}
        for table in CONTENT_TABLES:
            row_cls = CONTENT_ROWS[table]
            tbl = row_cls.__table__
            result = await session.execute(select(tbl).where(tbl.c.release_id == release_id))
            content[table] = [
                {k: v for k, v in r._mapping.items() if k not in _ROW_ONLY_COLUMNS} for r in result
            ]
        bundle = KBBundle(manifest=manifest, content=KBContent.model_validate(content), checksum=row.checksum)
        verify_bundle(bundle)
        return bundle

    # ------------------------------------------------------------------ lifecycle

    async def activate(
        self,
        session: AsyncSession,
        release_id: uuid.UUID,
        approver: Principal,
        gates: Sequence[ActivationGate],
    ) -> list[GateResult]:
        """Activate a draft release after independent pharmacist approval and gates.

        The previous active release (if any) is retired in the same transaction.
        Gate results are stored on the release row on success. On failure they are carried by
        :class:`ActivationGatesFailedError`; use :func:`activate_recording_failures` so they are
        persisted even though the activation transaction rolls back.

        Raises:
            ApprovalRequiredError: approver is not a pharmacist, or is the importer.
            KBReleaseStateError: release is not a draft, or is synthetic where that's forbidden.
            KBIntegrityError: content fails verification.
            ActivationGatesFailedError: a gate fails.
        """
        if not approver.has_role(Role.PHARMACIST):
            raise ApprovalRequiredError("Activating a KB release requires the pharmacist role.")
        row = await session.get(ReleaseRow, release_id, with_for_update=True)
        if row is None:
            raise NotFoundError("KB release not found.", release_id=str(release_id))
        if row.status != ReleaseStatus.DRAFT.value:
            raise KBReleaseStateError("Only draft releases can be activated.", release_status=row.status)
        if row.imported_by == approver.user_id:
            raise ApprovalRequiredError("The approver must be a different person from the importer.")
        if row.synthetic and not self._allow_synthetic:
            raise KBReleaseStateError("Synthetic KB releases cannot be activated in this environment.")

        bundle = await self.load_bundle(session, release_id)
        results = [gate(bundle) for gate in gates]
        row.gate_results = {
            "evaluated_at": self._clock().isoformat(),
            "results": [{"gate": r.gate, "passed": r.passed, "detail": r.detail} for r in results],
        }
        failed = [r for r in results if not r.passed]
        if failed:
            # The caller's transaction rolls back; ``activate_recording_failures`` stores these separately.
            raise ActivationGatesFailedError(
                "KB release failed activation gates", [f"{r.gate}: {r.detail}" for r in failed], row.gate_results
            )

        now = self._clock()
        await session.execute(
            update(ReleaseRow)
            .where(ReleaseRow.status == ReleaseStatus.ACTIVE.value)
            .values(status=ReleaseStatus.RETIRED.value, retired_at=now)
        )
        await session.flush()
        row.status = ReleaseStatus.ACTIVE.value
        row.approved_by = approver.user_id
        row.approved_at = now
        row.activated_at = now
        await session.flush()
        return results

    async def store_gate_results(self, session: AsyncSession, release_id: uuid.UUID, results: dict[str, Any]) -> None:
        """Record a (failed) gate evaluation on a draft release, for the lifecycle audit."""
        row = await session.get(ReleaseRow, release_id, with_for_update=True)
        if row is not None and row.status == ReleaseStatus.DRAFT.value:
            row.gate_results = results
            await session.flush()

    async def retire(self, session: AsyncSession, release_id: uuid.UUID, by: Principal) -> None:
        """Retire a draft or active release (admin or pharmacist).

        Retiring the active release leaves no active release. Readiness then fails, so
        checks are reported as unavailable rather than silently run without a KB.
        """
        if not by.roles & {Role.ADMIN, Role.PHARMACIST}:
            raise ApprovalRequiredError("Only admins or pharmacists may retire KB releases.")
        row = await session.get(ReleaseRow, release_id, with_for_update=True)
        if row is None:
            raise NotFoundError("KB release not found.", release_id=str(release_id))
        if row.status == ReleaseStatus.RETIRED.value:
            raise KBReleaseStateError("Release is already retired.", release_status=row.status)
        row.status = ReleaseStatus.RETIRED.value
        row.retired_at = self._clock()
        await session.flush()


async def activate_recording_failures(
    repo: KBReleaseRepository,
    factory: async_sessionmaker[AsyncSession],
    release_id: uuid.UUID,
    approver: Principal,
    gates: Sequence[ActivationGate],
) -> list[GateResult]:
    """Activate in one transaction; if gates fail, record their results in a second one and re-raise."""
    try:
        async with factory() as session, session.begin():
            return await repo.activate(session, release_id, approver, gates)
    except ActivationGatesFailedError as exc:
        async with factory() as session, session.begin():
            await repo.store_gate_results(session, release_id, exc.gate_results)
        raise
