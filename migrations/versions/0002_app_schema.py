"""App schema: check runs, findings, clinician actions, audit chain, FHIR outbox, idempotency.

Revision ID: 0002_app_schema
Revises: 0001_kb_schema
Create Date: 2026-11-28

Table DDL frozen from ``services/agent_api/db_models.py``. Adds:

* row-level security on every table, keyed on ``current_setting('app.tenant_id')``,
  with FORCE so the table owner is bound too. Only superusers and BYPASSRLS roles skip it;
  the application connects as a member of ``som_app``, which has neither;
* append-only triggers: ``check_run``, ``clinician_action`` and ``audit_chain`` never
  change; ``finding`` may only update ``tier`` and ``fhir_detected_issue_ref``;
* role ``som_app`` (NOLOGIN), granted DML on the app schema and SELECT on kb. Deployments
  create a LOGIN user that is a member of it.
"""

from __future__ import annotations

from alembic import op

revision = "0002_app_schema"
down_revision = "0001_kb_schema"
branch_labels = None
depends_on = None

RLS_TABLES = ('check_run', 'finding', 'clinician_action', 'audit_chain', 'fhir_outbox', 'idempotency')

DDL = (
    """
CREATE TABLE app.audit_chain (
    seq BIGSERIAL NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    prev_hash VARCHAR(64) NOT NULL,
    entry_hash VARCHAR(64) NOT NULL,
    event_json JSONB NOT NULL,
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_audit_chain PRIMARY KEY (seq),
    CONSTRAINT uq_audit_chain_entry_hash UNIQUE (entry_hash)
)
    """,
    """
CREATE TABLE app.check_run (
    id UUID NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    patient_ref VARCHAR(256) NOT NULL,
    requested_by VARCHAR(256) NOT NULL,
    trigger VARCHAR(32) NOT NULL,
    input_hash VARCHAR(64) NOT NULL,
    input_snapshot JSONB NOT NULL,
    engine_version VARCHAR(32) NOT NULL,
    policy_version VARCHAR(32) NOT NULL,
    policy_checksum VARCHAR(64) NOT NULL,
    kb_release_id VARCHAR(128) NOT NULL,
    kb_version VARCHAR(64) NOT NULL,
    kb_checksum VARCHAR(64) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    duration_ms INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL,
    result_json JSONB NOT NULL,
    CONSTRAINT pk_check_run PRIMARY KEY (id)
)
    """,
    """
CREATE INDEX ix_check_run_patient ON app.check_run (tenant_id, patient_ref, started_at)
    """,
    """
CREATE TABLE app.fhir_outbox (
    id UUID NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    check_run_id UUID NOT NULL,
    bundle_json JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    sent_at TIMESTAMP WITH TIME ZONE,
    attempts INTEGER DEFAULT 0 NOT NULL,
    last_error TEXT,
    CONSTRAINT pk_fhir_outbox PRIMARY KEY (id)
)
    """,
    """
CREATE INDEX ix_fhir_outbox_pending ON app.fhir_outbox (sent_at, created_at)
    """,
    """
CREATE TABLE app.idempotency (
    tenant_id VARCHAR(128) NOT NULL,
    user_id VARCHAR(256) NOT NULL,
    key VARCHAR(128) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    check_run_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_idempotency PRIMARY KEY (tenant_id, user_id, key)
)
    """,
    """
CREATE TABLE app.finding (
    id UUID NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    check_run_id UUID NOT NULL,
    finding_key VARCHAR(64) NOT NULL,
    check_code VARCHAR(8) NOT NULL,
    kind VARCHAR(64) NOT NULL,
    severity VARCHAR(32) NOT NULL,
    tier VARCHAR(16),
    ingredients TEXT[] NOT NULL,
    evidence_labels JSONB NOT NULL,
    payload_json JSONB NOT NULL,
    fhir_detected_issue_ref VARCHAR(256),
    CONSTRAINT pk_finding PRIMARY KEY (id),
    CONSTRAINT fk_finding_check_run_id_check_run FOREIGN KEY(check_run_id) REFERENCES app.check_run (id) ON DELETE RESTRICT
)
    """,
    """
CREATE INDEX ix_finding_key ON app.finding (tenant_id, finding_key)
    """,
    """
CREATE INDEX ix_finding_run ON app.finding (check_run_id)
    """,
    """
CREATE TABLE app.clinician_action (
    id UUID NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    finding_id UUID NOT NULL,
    user_id VARCHAR(256) NOT NULL,
    action VARCHAR(16) NOT NULL,
    override_reason_code VARCHAR(64),
    comment TEXT,
    at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_clinician_action PRIMARY KEY (id),
    CONSTRAINT fk_clinician_action_finding_id_finding FOREIGN KEY(finding_id) REFERENCES app.finding (id) ON DELETE RESTRICT
)
    """,
)

FUNCTIONS = (
    """
    CREATE FUNCTION app.append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'app: % is append-only (% rejected)', TG_TABLE_NAME, TG_OP
            USING ERRCODE = 'integrity_constraint_violation';
    END $$;
    """,
    """
    CREATE FUNCTION app.finding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' OR
           (to_jsonb(NEW) - 'tier' - 'fhir_detected_issue_ref') <> (to_jsonb(OLD) - 'tier' - 'fhir_detected_issue_ref') THEN
            RAISE EXCEPTION 'app: finding is append-only except tier and fhir_detected_issue_ref'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END $$;
    """,
)


def upgrade() -> None:
    """Create the app schema with RLS and append-only guarantees."""
    op.execute("CREATE SCHEMA IF NOT EXISTS app")
    for stmt in DDL:
        op.execute(stmt)
    for fn in FUNCTIONS:
        op.execute(fn)
    for table in ("check_run", "clinician_action", "audit_chain"):
        op.execute(f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON app.{table} "
                   "FOR EACH ROW EXECUTE FUNCTION app.append_only()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON app.{table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION app.append_only()")
    op.execute("CREATE TRIGGER finding_guard BEFORE UPDATE OR DELETE ON app.finding "
               "FOR EACH ROW EXECUTE FUNCTION app.finding_guard()")
    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE app.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE app.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON app.{table} "
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    op.execute(
        """
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'som_app') THEN
                CREATE ROLE som_app NOLOGIN;
            END IF;
        END $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA app, kb TO som_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA app TO som_app")
    op.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO som_app")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA kb TO som_app")


def downgrade() -> None:
    """Refused: clinical audit data must be retained (data retention policy)."""
    raise RuntimeError("0002_app_schema cannot be downgraded: audit and check-run data must be retained")
