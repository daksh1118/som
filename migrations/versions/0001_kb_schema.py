"""KB schema: immutable, checksummed releases.

Revision ID: 0001_kb_schema
Revises:
Create Date: 2026-11-28

The table DDL below is frozen from ``knowledge_base/models.py`` at the time of writing.
``tests/integration/test_migrations.py`` checks the migrated schema still matches the
models. Never edit an applied migration; add a new revision.

Immutability is enforced here, in the database:
* content rows may only be INSERTed while their release is ``draft``; UPDATE/DELETE never;
* a release's identity columns (version, checksum, source, label, importer) never change;
* status moves only draft→active, draft→retired, active→retired; releases are never deleted.
"""

from __future__ import annotations

from alembic import context, op

revision = "0001_kb_schema"
down_revision = None
branch_labels = None
depends_on = None

CONTENT_TABLES = ('allergy_class', 'criteria_rule', 'crosswalk', 'dose_limit', 'drug_disease', 'hepatic_rule', 'ingredient', 'interaction', 'product', 'product_ingredient', 'renal_rule')

DDL = (
    """
CREATE TABLE kb.release (
    id UUID NOT NULL,
    version VARCHAR(64) NOT NULL,
    source_name TEXT NOT NULL,
    source_version TEXT NOT NULL,
    synthetic BOOLEAN NOT NULL,
    label TEXT NOT NULL,
    description TEXT NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    loaded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    imported_by TEXT NOT NULL,
    approved_by TEXT,
    approved_at TIMESTAMP WITH TIME ZONE,
    activated_at TIMESTAMP WITH TIME ZONE,
    retired_at TIMESTAMP WITH TIME ZONE,
    gate_results JSONB DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT pk_release PRIMARY KEY (id),
    CONSTRAINT ck_release_status_enum CHECK (status IN ('draft', 'active', 'retired')),
    CONSTRAINT ck_release_checksum_hex CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_release_active_needs_independent_approval CHECK (status <> 'active' OR (approved_by IS NOT NULL AND approved_by <> imported_by)),
    CONSTRAINT uq_release_version UNIQUE (version)
)
    """,
    """
CREATE UNIQUE INDEX uq_release_single_active ON kb.release (status) WHERE status = 'active'
    """,
    """
CREATE TABLE kb.allergy_class (
    release_id UUID NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    allergy_class_code VARCHAR(128) NOT NULL,
    cross_reactivity_level VARCHAR(16) NOT NULL,
    CONSTRAINT pk_allergy_class PRIMARY KEY (release_id, ingredient_id, allergy_class_code),
    CONSTRAINT ck_allergy_class_cross_reactivity_level_enum CHECK (cross_reactivity_level IN ('primary', 'cross')),
    CONSTRAINT fk_allergy_class_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.criteria_rule (
    release_id UUID NOT NULL,
    id VARCHAR(128) NOT NULL,
    criteria_set VARCHAR(16) NOT NULL,
    logic_json JSONB NOT NULL,
    severity VARCHAR(32) NOT NULL,
    citation TEXT NOT NULL,
    CONSTRAINT pk_criteria_rule PRIMARY KEY (release_id, id),
    CONSTRAINT ck_criteria_rule_criteria_set_enum CHECK (criteria_set IN ('beers2023', 'stopp_v3', 'start_v3', 'acb', 'qt', 'aware')),
    CONSTRAINT ck_criteria_rule_severity_enum CHECK (severity IN ('contraindicated', 'major', 'moderate', 'minor')),
    CONSTRAINT fk_criteria_rule_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.crosswalk (
    release_id UUID NOT NULL,
    snomed_id VARCHAR(128) NOT NULL,
    atc_code VARCHAR(7),
    external_kb_id VARCHAR(128),
    mapped_by TEXT NOT NULL,
    verified_by TEXT,
    verified_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_crosswalk PRIMARY KEY (release_id, snomed_id),
    CONSTRAINT fk_crosswalk_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.dose_limit (
    release_id UUID NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    route VARCHAR(32) NOT NULL,
    age_group VARCHAR(16) NOT NULL,
    max_single NUMERIC(18, 6),
    max_daily NUMERIC(18, 6),
    unit_ucum VARCHAR(64) NOT NULL,
    source_ref TEXT NOT NULL,
    CONSTRAINT pk_dose_limit PRIMARY KEY (release_id, ingredient_id, route, age_group),
    CONSTRAINT ck_dose_limit_route_enum CHECK (route IN ('oral', 'intravenous', 'intramuscular', 'subcutaneous', 'topical', 'inhalation', 'rectal', 'sublingual', 'transdermal', 'ophthalmic', 'otic', 'nasal', 'vaginal', 'any')),
    CONSTRAINT ck_dose_limit_age_group_enum CHECK (age_group IN ('any', 'paediatric', 'adult', 'older_adult')),
    CONSTRAINT ck_dose_limit_has_limit CHECK (max_single IS NOT NULL OR max_daily IS NOT NULL),
    CONSTRAINT fk_dose_limit_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.drug_disease (
    release_id UUID NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    condition_code_system VARCHAR(64) NOT NULL,
    condition_code VARCHAR(128) NOT NULL,
    severity VARCHAR(32) NOT NULL,
    note TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    CONSTRAINT pk_drug_disease PRIMARY KEY (release_id, ingredient_id, condition_code_system, condition_code),
    CONSTRAINT ck_drug_disease_severity_enum CHECK (severity IN ('contraindicated', 'major', 'moderate', 'minor')),
    CONSTRAINT ck_drug_disease_condition_code_system_enum CHECK (condition_code_system IN ('http://hl7.org/fhir/sid/icd-10', 'http://snomed.info/sct')),
    CONSTRAINT fk_drug_disease_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.hepatic_rule (
    release_id UUID NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    child_pugh_class VARCHAR(1) NOT NULL,
    action VARCHAR(16) NOT NULL,
    note TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    CONSTRAINT pk_hepatic_rule PRIMARY KEY (release_id, ingredient_id, child_pugh_class),
    CONSTRAINT ck_hepatic_rule_child_pugh_class_enum CHECK (child_pugh_class IN ('A', 'B', 'C')),
    CONSTRAINT ck_hepatic_rule_action_enum CHECK (action IN ('avoid', 'reduce', 'monitor')),
    CONSTRAINT fk_hepatic_rule_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.ingredient (
    release_id UUID NOT NULL,
    id VARCHAR(128) NOT NULL,
    snomed_substance_id VARCHAR(128),
    atc_code VARCHAR(7),
    name TEXT NOT NULL,
    synonyms TEXT[] DEFAULT '{}' NOT NULL,
    CONSTRAINT pk_ingredient PRIMARY KEY (release_id, id),
    CONSTRAINT fk_ingredient_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.interaction (
    release_id UUID NOT NULL,
    id VARCHAR(128) NOT NULL,
    ingredient_a VARCHAR(128) NOT NULL,
    ingredient_b VARCHAR(128) NOT NULL,
    severity VARCHAR(32) NOT NULL,
    mechanism TEXT NOT NULL,
    management TEXT NOT NULL,
    evidence_level VARCHAR(32) NOT NULL,
    source_ref TEXT NOT NULL,
    CONSTRAINT pk_interaction PRIMARY KEY (release_id, id),
    CONSTRAINT ck_interaction_severity_enum CHECK (severity IN ('contraindicated', 'major', 'moderate', 'minor')),
    CONSTRAINT ck_interaction_evidence_level_enum CHECK (evidence_level IN ('established', 'probable', 'suspected', 'theoretical', 'unknown')),
    CONSTRAINT ck_interaction_distinct_ingredients CHECK (ingredient_a <> ingredient_b),
    CONSTRAINT fk_interaction_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE INDEX ix_interaction_pair ON kb.interaction (release_id, ingredient_a, ingredient_b)
    """,
    """
CREATE TABLE kb.product (
    release_id UUID NOT NULL,
    id VARCHAR(128) NOT NULL,
    snomed_product_id VARCHAR(128),
    brand_name TEXT NOT NULL,
    manufacturer TEXT,
    dose_form TEXT NOT NULL,
    route VARCHAR(32) NOT NULL,
    is_fdc BOOLEAN NOT NULL,
    CONSTRAINT pk_product PRIMARY KEY (release_id, id),
    CONSTRAINT ck_product_route_enum CHECK (route IN ('oral', 'intravenous', 'intramuscular', 'subcutaneous', 'topical', 'inhalation', 'rectal', 'sublingual', 'transdermal', 'ophthalmic', 'otic', 'nasal', 'vaginal', 'any')),
    CONSTRAINT fk_product_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.product_ingredient (
    release_id UUID NOT NULL,
    product_id VARCHAR(128) NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    strength_value NUMERIC(18, 6) NOT NULL,
    strength_unit_ucum VARCHAR(64) NOT NULL,
    CONSTRAINT pk_product_ingredient PRIMARY KEY (release_id, product_id, ingredient_id),
    CONSTRAINT ck_product_ingredient_strength_positive CHECK (strength_value > 0),
    CONSTRAINT fk_product_ingredient_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
    """
CREATE TABLE kb.renal_rule (
    release_id UUID NOT NULL,
    seq INTEGER NOT NULL,
    ingredient_id VARCHAR(128) NOT NULL,
    metric VARCHAR(8) NOT NULL,
    min NUMERIC(18, 6),
    max NUMERIC(18, 6),
    action VARCHAR(16) NOT NULL,
    note TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    CONSTRAINT pk_renal_rule PRIMARY KEY (release_id, seq),
    CONSTRAINT ck_renal_rule_metric_enum CHECK (metric IN ('crcl', 'egfr')),
    CONSTRAINT ck_renal_rule_action_enum CHECK (action IN ('avoid', 'reduce', 'monitor')),
    CONSTRAINT ck_renal_rule_has_bound CHECK ("min" IS NOT NULL OR "max" IS NOT NULL),
    CONSTRAINT fk_renal_rule_release_id_release FOREIGN KEY(release_id) REFERENCES kb.release (id) ON DELETE RESTRICT
)
    """,
)

FUNCTIONS = (
    """
    CREATE FUNCTION kb.content_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE s text;
    BEGIN
        SELECT status INTO s FROM kb.release WHERE id = NEW.release_id;
        IF s IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'kb: rows can only be added to a draft release (release % is %)',
                NEW.release_id, coalesce(s, 'missing') USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END $$;
    """,
    """
    CREATE FUNCTION kb.content_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'kb: release content is immutable (% on %)', TG_OP, TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
    END $$;
    """,
    """
    CREATE FUNCTION kb.release_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'kb: releases are never deleted; retire instead'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF NEW.id <> OLD.id OR NEW.version <> OLD.version OR NEW.checksum <> OLD.checksum
           OR NEW.source_name <> OLD.source_name OR NEW.source_version <> OLD.source_version
           OR NEW.synthetic <> OLD.synthetic OR NEW.label <> OLD.label
           OR NEW.description <> OLD.description OR NEW.imported_by <> OLD.imported_by
           OR NEW.loaded_at <> OLD.loaded_at THEN
            RAISE EXCEPTION 'kb: release identity columns are immutable'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF NEW.status <> OLD.status AND NOT (
               (OLD.status = 'draft'  AND NEW.status IN ('active', 'retired'))
            OR (OLD.status = 'active' AND NEW.status = 'retired')) THEN
            RAISE EXCEPTION 'kb: illegal release transition % -> %', OLD.status, NEW.status
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF OLD.status <> 'draft' AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by
                                      OR NEW.approved_at IS DISTINCT FROM OLD.approved_at) THEN
            RAISE EXCEPTION 'kb: approval of a non-draft release cannot change'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END $$;
    """,
)


def upgrade() -> None:
    """Create the kb schema, tables, trigram index and immutability triggers."""
    # TEST-ONLY escape hatch: `alembic -x trgm=skip upgrade head` for PostgreSQL builds that
    # don't ship contrib (e.g. embedded test servers). Deployments never pass it, and the
    # trigram index is required by the normaliser (S4).
    skip_trgm = context.get_x_argument(as_dictionary=True).get("trgm") == "skip"
    op.execute("CREATE SCHEMA IF NOT EXISTS kb")
    if not skip_trgm:
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for stmt in DDL:
        op.execute(stmt)
    if not skip_trgm:
        # S4 step 3: trigram fuzzy brand search.
        op.execute(
            "CREATE INDEX ix_product_brand_trgm ON kb.product USING gin (lower(brand_name) gin_trgm_ops)"
        )
    for fn in FUNCTIONS:
        op.execute(fn)
    op.execute(
        "CREATE TRIGGER release_guard BEFORE UPDATE OR DELETE ON kb.release "
        "FOR EACH ROW EXECUTE FUNCTION kb.release_guard()"
    )
    for table in CONTENT_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_insert_guard BEFORE INSERT ON kb.{table} "
            "FOR EACH ROW EXECUTE FUNCTION kb.content_insert_guard()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON kb.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION kb.content_immutable()"
        )


def downgrade() -> None:
    """Drop the kb schema. Refused if any non-draft release exists (audit retention)."""
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM kb.release WHERE status <> 'draft') THEN
                RAISE EXCEPTION 'refusing to drop kb schema: activated releases must be retained';
            END IF;
        END $$;
        """
    )
    op.execute("DROP SCHEMA kb CASCADE")
