"""Shadow risk-model scores (ADR-0016).

Revision ID: 0007_risk_shadow_score
Revises: 0006_retention
Create Date: 2026-12-01

* ``app.risk_shadow_score``: one prediction of the hospital-trained risk model per check run.
  Never shown to clinicians. No patient reference: joined through ``check_run_id``.
* Same guarantees as the other clinical tables: row-level security per tenant (FORCE), append-only
  except the audited retention purge (``app.append_only``), and the purge role can delete.
"""

from __future__ import annotations

from alembic import op

revision = "0007_risk_shadow_score"
down_revision = "0006_retention"
branch_labels = None
depends_on = None

RLS_TABLES = ("risk_shadow_score",)

DDL = (
    """
CREATE TABLE app.risk_shadow_score (
    id UUID NOT NULL,
    tenant_id VARCHAR(128) NOT NULL,
    check_run_id UUID NOT NULL,
    model_id VARCHAR(128) NOT NULL,
    feature_set_version VARCHAR(16) NOT NULL,
    probability DOUBLE PRECISION NOT NULL,
    band VARCHAR(8) NOT NULL,
    top_factors JSONB NOT NULL,
    features JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_risk_shadow_score PRIMARY KEY (id),
    CONSTRAINT ck_risk_shadow_score_probability_range CHECK (probability >= 0 AND probability <= 1),
    CONSTRAINT fk_risk_shadow_score_check_run_id_check_run FOREIGN KEY(check_run_id)
        REFERENCES app.check_run (id) ON DELETE RESTRICT
)
    """,
    """
CREATE INDEX ix_risk_shadow_score_run ON app.risk_shadow_score (check_run_id)
    """,
)


def upgrade() -> None:
    """Create the table with RLS, append-only triggers and grants."""
    for stmt in DDL:
        op.execute(stmt)
    op.execute("CREATE TRIGGER risk_shadow_score_append_only BEFORE UPDATE OR DELETE ON app.risk_shadow_score "
               "FOR EACH ROW EXECUTE FUNCTION app.append_only()")
    op.execute("CREATE TRIGGER risk_shadow_score_no_truncate BEFORE TRUNCATE ON app.risk_shadow_score "
               "FOR EACH STATEMENT EXECUTE FUNCTION app.append_only()")
    op.execute("ALTER TABLE app.risk_shadow_score ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE app.risk_shadow_score FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON app.risk_shadow_score "
        "USING (tenant_id = current_setting('app.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
    )
    op.execute("GRANT SELECT, INSERT ON app.risk_shadow_score TO som_app")
    op.execute("GRANT SELECT, DELETE ON app.risk_shadow_score TO som_retention")


def downgrade() -> None:
    """Refused: shadow scores are part of the clinical record kept under the retention policy."""
    raise RuntimeError("0007_risk_shadow_score cannot be downgraded")
