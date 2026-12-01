"""SQLAlchemy models for the ``app`` schema (migration 0002).

* ``tenant_id`` on every row, with PostgreSQL row-level security keyed on the
  transaction-local setting ``app.tenant_id`` (see :func:`services.agent_api.persistence.set_tenant`).
* ``check_run`` stores the input **snapshot**, not just its hash, so any past result can be
  re-run exactly. It also stores the engine version, policy checksum and KB release identity.
* ``check_run``, ``finding``, ``clinician_action`` and ``audit_chain`` are append-only
  (database triggers). The one permitted update is ``finding.fhir_detected_issue_ref`` and
  ``finding.tier``, set later by the outbox sender and the Phase 4 prioritiser.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from knowledge_base.models import NAMING

APP_SCHEMA = "app"


class AppBase(DeclarativeBase):
    """Declarative base for the app schema."""

    metadata = MetaData(schema=APP_SCHEMA, naming_convention=NAMING)


def _now() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), server_default=text("now()"))


class CheckRunRow(AppBase):
    """``app.check_run``: one medication-safety check."""

    __tablename__ = "check_run"
    __table_args__ = (Index("ix_check_run_patient", "tenant_id", "patient_ref", "started_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    patient_ref: Mapped[str] = mapped_column(String(256))
    requested_by: Mapped[str] = mapped_column(String(256))
    trigger: Mapped[str] = mapped_column(String(32))
    input_hash: Mapped[str] = mapped_column(String(64))
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    engine_version: Mapped[str] = mapped_column(String(32))
    policy_version: Mapped[str] = mapped_column(String(32))
    policy_checksum: Mapped[str] = mapped_column(String(64))
    kb_release_id: Mapped[str] = mapped_column(String(128))
    kb_version: Mapped[str] = mapped_column(String(64))
    kb_checksum: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    result_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    department: Mapped[str | None] = mapped_column(String(128))


class FindingRow(AppBase):
    """``app.finding``."""

    __tablename__ = "finding"
    __table_args__ = (
        Index("ix_finding_run", "check_run_id"),
        Index("ix_finding_key", "tenant_id", "finding_key"),
        Index("ix_finding_suppression", "tenant_id", "suppression_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    check_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app.check_run.id", ondelete="RESTRICT")
    )
    finding_key: Mapped[str] = mapped_column(String(64))
    check_code: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(32))
    tier: Mapped[str | None] = mapped_column(String(16))
    final_severity: Mapped[str | None] = mapped_column(String(32))
    suppression_key: Mapped[str | None] = mapped_column(String(64))
    ingredients: Mapped[list[str]] = mapped_column(ARRAY(Text))
    evidence_labels: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fhir_detected_issue_ref: Mapped[str | None] = mapped_column(String(256))


class ClinicianActionRow(AppBase):
    """``app.clinician_action`` (written from Phase 4)."""

    __tablename__ = "clinician_action"
    __table_args__ = (
        CheckConstraint("action IN ('accept', 'override', 'modify')", name="action_enum"),
        CheckConstraint("action <> 'override' OR override_reason_code IS NOT NULL", name="override_reason"),
        Index("ix_clinician_action_finding", "finding_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    finding_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("app.finding.id", ondelete="RESTRICT"))
    user_id: Mapped[str] = mapped_column(String(256))
    action: Mapped[str] = mapped_column(String(16))
    override_reason_code: Mapped[str | None] = mapped_column(String(64))
    comment: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(String(128))
    at: Mapped[dt.datetime] = _now()


class AuditChainRow(AppBase):
    """``app.audit_chain``: append-only, hash-chained, tamper-evident."""

    __tablename__ = "audit_chain"
    __table_args__ = (Index("ix_audit_chain_tenant_shard_seq", "tenant_id", "shard", text("seq DESC")),)

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    shard: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True)
    event_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))


class FhirOutboxRow(AppBase):
    """``app.fhir_outbox``: FHIR transaction bundles (DetectedIssue, AuditEvent, Provenance) to send."""

    __tablename__ = "fhir_outbox"
    __table_args__ = (Index("ix_fhir_outbox_pending", "sent_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    check_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    bundle_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[dt.datetime] = _now()
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)


class IdempotencyRow(AppBase):
    """``app.idempotency``: durable record of POST idempotency keys (Redis is the fast path)."""

    __tablename__ = "idempotency"

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    check_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[dt.datetime] = _now()


class RiskShadowScoreRow(AppBase):
    """``app.risk_shadow_score`` (migration 0007): one shadow risk-model prediction per check.

    Never shown to clinicians. Holds no patient reference (joined through ``check_run_id``), so it
    follows the check run through retention and erasure. Append-only.
    """

    __tablename__ = "risk_shadow_score"
    __table_args__ = (
        Index("ix_risk_shadow_score_run", "check_run_id"),
        CheckConstraint("probability >= 0 AND probability <= 1", name="probability_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128))
    check_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("check_run.id", ondelete="RESTRICT"))
    model_id: Mapped[str] = mapped_column(String(128))
    feature_set_version: Mapped[str] = mapped_column(String(16))
    probability: Mapped[float] = mapped_column(Double)
    band: Mapped[str] = mapped_column(String(8))
    top_factors: Mapped[list[Any]] = mapped_column(JSONB)
    features: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[dt.datetime] = _now()


RLS_TABLES = (
    "check_run", "finding", "clinician_action", "audit_chain", "fhir_outbox", "idempotency", "risk_shadow_score",
)
