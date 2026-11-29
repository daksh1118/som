"""Prioritisation and clinician actions: suppression key, final severity, departments.

Revision ID: 0003_prioritisation
Revises: 0002_app_schema
Create Date: 2026-11-29
"""

from __future__ import annotations

from alembic import op

revision = "0003_prioritisation"
down_revision = "0002_app_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add S7 columns (nullable: rows written before Phase 4 have none)."""
    op.execute("ALTER TABLE app.finding ADD COLUMN final_severity VARCHAR(32)")
    op.execute("ALTER TABLE app.finding ADD COLUMN suppression_key VARCHAR(64)")
    op.execute("CREATE INDEX ix_finding_suppression ON app.finding (tenant_id, suppression_key)")
    op.execute("ALTER TABLE app.check_run ADD COLUMN department VARCHAR(128)")
    op.execute("ALTER TABLE app.clinician_action ADD COLUMN department VARCHAR(128)")
    op.execute(
        "ALTER TABLE app.clinician_action ADD CONSTRAINT ck_clinician_action_action_enum "
        "CHECK (action IN ('accept', 'override', 'modify'))"
    )
    op.execute(
        "ALTER TABLE app.clinician_action ADD CONSTRAINT ck_clinician_action_override_reason "
        "CHECK (action <> 'override' OR override_reason_code IS NOT NULL)"
    )
    op.execute("CREATE INDEX ix_clinician_action_finding ON app.clinician_action (finding_id)")
    # KB writes use a separate role: the clinical request path (som_app) can only read the KB.
    op.execute(
        """
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'som_kb_admin') THEN
                CREATE ROLE som_kb_admin NOLOGIN;
            END IF;
        END $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA kb TO som_kb_admin")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA kb TO som_kb_admin")


def downgrade() -> None:
    """Refused: audit data must be retained."""
    raise RuntimeError("0003_prioritisation cannot be downgraded")
