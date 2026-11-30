"""Retention purge: a narrow, audited exception to append-only for expired clinical data.

Revision ID: 0006_retention
Revises: 0005_audit_chain_shards
Create Date: 2026-12-01

* Role ``som_retention`` (NOLOGIN): SELECT + DELETE on check runs, findings, clinician actions,
  FHIR outbox and idempotency; SELECT + INSERT on the audit chain (it records each purge). It
  can't UPDATE anything, and it has no access to the KB schema.
* The append-only triggers allow DELETE only when **both** hold: the session user is a member of
  ``som_retention``, and the transaction set ``app.retention_purge = 'on'``. UPDATE and TRUNCATE
  stay rejected for everyone. The app role (``som_app``) still has no DELETE grant at all.
* The audit hash chain is never purged by this path (own trigger function, no exception).
"""

from __future__ import annotations

from alembic import op

revision = "0006_retention"
down_revision = "0005_audit_chain_shards"
branch_labels = None
depends_on = None

PURGE_ALLOWED = (
    "TG_OP = 'DELETE' AND pg_has_role(session_user, 'som_retention', 'MEMBER') "
    "AND current_setting('app.retention_purge', true) = 'on'"
)


def upgrade() -> None:
    """Create the role, the purge-aware trigger functions and the grants."""
    op.execute(
        """
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'som_retention') THEN
                CREATE ROLE som_retention NOLOGIN;
            END IF;
        END $$;
        """
    )
    # The audit chain gets its own function without any exception.
    op.execute(
        """
        CREATE FUNCTION app.audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'app: % is append-only (% rejected)', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'integrity_constraint_violation';
        END $$;
        """
    )
    for trig in ("audit_chain_append_only", "audit_chain_no_truncate"):
        op.execute(f"DROP TRIGGER {trig} ON app.audit_chain")
    op.execute(
        "CREATE TRIGGER audit_chain_append_only BEFORE UPDATE OR DELETE ON app.audit_chain "
        "FOR EACH ROW EXECUTE FUNCTION app.audit_append_only()"
    )
    op.execute(
        "CREATE TRIGGER audit_chain_no_truncate BEFORE TRUNCATE ON app.audit_chain "
        "FOR EACH STATEMENT EXECUTE FUNCTION app.audit_append_only()"
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION app.append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_LEVEL = 'ROW' AND {PURGE_ALLOWED} THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'app: % is append-only (% rejected)', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'integrity_constraint_violation';
        END $$;
        """
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION app.finding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF {PURGE_ALLOWED} THEN
                RETURN OLD;
            END IF;
            IF TG_OP = 'DELETE' OR
               (to_jsonb(NEW) - 'tier' - 'fhir_detected_issue_ref') <> (to_jsonb(OLD) - 'tier' - 'fhir_detected_issue_ref') THEN
                RAISE EXCEPTION 'app: finding is append-only except tier and fhir_detected_issue_ref'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA app TO som_retention")
    op.execute(
        "GRANT SELECT, DELETE ON app.check_run, app.finding, app.clinician_action, app.fhir_outbox, app.idempotency "
        "TO som_retention"
    )
    op.execute("GRANT SELECT, INSERT ON app.audit_chain TO som_retention")
    op.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO som_retention")


def downgrade() -> None:
    """Refused: purges already performed can't be undone, and the triggers must stay strict."""
    raise RuntimeError("0006_retention cannot be downgraded")
