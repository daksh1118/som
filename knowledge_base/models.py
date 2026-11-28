"""SQLAlchemy 2.x table definitions for the ``kb`` schema.

Differences from the specification's data model (see ADR-0003):
* every content table has ``release_id``, so each release is a complete, immutable snapshot;
* ``kb.release`` adds ``synthetic``, ``label``, ``imported_by``, ``approved_at``,
  ``activated_at``, ``retired_at`` and ``gate_results`` for lifecycle auditing.

Immutability (rows of a non-draft release can't change, the checksum can't change) is
enforced by PostgreSQL triggers in migration ``0001``. It is not left to application code.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from knowledge_base.domain import (
    AgeGroup,
    ChildPughClass,
    ConditionCodeSystem,
    CriteriaSet,
    CrossReactivity,
    EvidenceLevel,
    ReleaseStatus,
    RenalMetric,
    Route,
    RuleAction,
    Severity,
)

KB_SCHEMA = "kb"
NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class KBBase(DeclarativeBase):
    """Declarative base for the kb schema."""

    metadata = MetaData(schema=KB_SCHEMA, naming_convention=NAMING)


def enum_check(column: str, enum: type[StrEnum], name: str | None = None) -> CheckConstraint:
    """CHECK constraint restricting a text column to an enum's values."""
    values = ", ".join(f"'{e.value}'" for e in enum)
    return CheckConstraint(f"{column} IN ({values})", name=name or f"{column}_enum")


_NUM = Numeric(18, 6)
_RID = "kb.release.id"


def _release_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(_RID, ondelete="RESTRICT"), primary_key=True)


class ReleaseRow(KBBase):
    """``kb.release``: one row per imported release."""

    __tablename__ = "release"
    __table_args__ = (
        enum_check("status", ReleaseStatus),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="checksum_hex"),
        CheckConstraint(
            "status <> 'active' OR (approved_by IS NOT NULL AND approved_by <> imported_by)",
            name="active_needs_independent_approval",
        ),
        Index("uq_release_single_active", "status", unique=True, postgresql_where=text("status = 'active'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    version: Mapped[str] = mapped_column(String(64), unique=True)
    source_name: Mapped[str] = mapped_column(Text)
    source_version: Mapped[str] = mapped_column(Text)
    synthetic: Mapped[bool]
    label: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    checksum: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=ReleaseStatus.DRAFT.value)
    loaded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    imported_by: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str | None] = mapped_column(Text)
    approved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    gate_results: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class IngredientRow(KBBase):
    """``kb.ingredient``."""

    __tablename__ = "ingredient"
    release_id: Mapped[uuid.UUID] = _release_fk()
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    snomed_substance_id: Mapped[str | None] = mapped_column(String(128))
    atc_code: Mapped[str | None] = mapped_column(String(7))
    name: Mapped[str] = mapped_column(Text)
    synonyms: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))


class ProductRow(KBBase):
    """``kb.product``."""

    __tablename__ = "product"
    __table_args__ = (enum_check("route", Route),)
    release_id: Mapped[uuid.UUID] = _release_fk()
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    snomed_product_id: Mapped[str | None] = mapped_column(String(128))
    brand_name: Mapped[str] = mapped_column(Text)
    manufacturer: Mapped[str | None] = mapped_column(Text)
    dose_form: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(String(32))
    is_fdc: Mapped[bool]


class ProductIngredientRow(KBBase):
    """``kb.product_ingredient``."""

    __tablename__ = "product_ingredient"
    __table_args__ = (CheckConstraint("strength_value > 0", name="strength_positive"),)
    release_id: Mapped[uuid.UUID] = _release_fk()
    product_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ingredient_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    strength_value: Mapped[Decimal] = mapped_column(_NUM)
    strength_unit_ucum: Mapped[str] = mapped_column(String(64))


class InteractionRow(KBBase):
    """``kb.interaction``."""

    __tablename__ = "interaction"
    __table_args__ = (
        enum_check("severity", Severity),
        enum_check("evidence_level", EvidenceLevel),
        CheckConstraint("ingredient_a <> ingredient_b", name="distinct_ingredients"),
        Index("ix_interaction_pair", "release_id", "ingredient_a", "ingredient_b"),
    )
    release_id: Mapped[uuid.UUID] = _release_fk()
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ingredient_a: Mapped[str] = mapped_column(String(128))
    ingredient_b: Mapped[str] = mapped_column(String(128))
    severity: Mapped[str] = mapped_column(String(32))
    mechanism: Mapped[str] = mapped_column(Text)
    management: Mapped[str] = mapped_column(Text)
    evidence_level: Mapped[str] = mapped_column(String(32))
    source_ref: Mapped[str] = mapped_column(Text)


class AllergyClassRow(KBBase):
    """``kb.allergy_class``."""

    __tablename__ = "allergy_class"
    __table_args__ = (enum_check("cross_reactivity_level", CrossReactivity),)
    release_id: Mapped[uuid.UUID] = _release_fk()
    ingredient_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    allergy_class_code: Mapped[str] = mapped_column(String(128), primary_key=True)
    cross_reactivity_level: Mapped[str] = mapped_column(String(16))


class DrugDiseaseRow(KBBase):
    """``kb.drug_disease``."""

    __tablename__ = "drug_disease"
    __table_args__ = (
        enum_check("severity", Severity),
        enum_check("condition_code_system", ConditionCodeSystem),
    )
    release_id: Mapped[uuid.UUID] = _release_fk()
    ingredient_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    condition_code_system: Mapped[str] = mapped_column(String(64), primary_key=True)
    condition_code: Mapped[str] = mapped_column(String(128), primary_key=True)
    severity: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(Text)
    source_ref: Mapped[str] = mapped_column(Text)


class RenalRuleRow(KBBase):
    """``kb.renal_rule`` (surrogate ``seq`` key; ranges validated non-overlapping on import)."""

    __tablename__ = "renal_rule"
    __table_args__ = (
        enum_check("metric", RenalMetric),
        enum_check("action", RuleAction),
        CheckConstraint('"min" IS NOT NULL OR "max" IS NOT NULL', name="has_bound"),
    )
    release_id: Mapped[uuid.UUID] = _release_fk()
    seq: Mapped[int] = mapped_column(primary_key=True)
    ingredient_id: Mapped[str] = mapped_column(String(128))
    metric: Mapped[str] = mapped_column(String(8))
    min: Mapped[Decimal | None] = mapped_column(_NUM)
    max: Mapped[Decimal | None] = mapped_column(_NUM)
    action: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    source_ref: Mapped[str] = mapped_column(Text)


class HepaticRuleRow(KBBase):
    """``kb.hepatic_rule``."""

    __tablename__ = "hepatic_rule"
    __table_args__ = (enum_check("child_pugh_class", ChildPughClass), enum_check("action", RuleAction))
    release_id: Mapped[uuid.UUID] = _release_fk()
    ingredient_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    child_pugh_class: Mapped[str] = mapped_column(String(1), primary_key=True)
    action: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    source_ref: Mapped[str] = mapped_column(Text)


class DoseLimitRow(KBBase):
    """``kb.dose_limit``."""

    __tablename__ = "dose_limit"
    __table_args__ = (
        enum_check("route", Route),
        enum_check("age_group", AgeGroup),
        CheckConstraint("max_single IS NOT NULL OR max_daily IS NOT NULL", name="has_limit"),
    )
    release_id: Mapped[uuid.UUID] = _release_fk()
    ingredient_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    route: Mapped[str] = mapped_column(String(32), primary_key=True)
    age_group: Mapped[str] = mapped_column(String(16), primary_key=True)
    max_single: Mapped[Decimal | None] = mapped_column(_NUM)
    max_daily: Mapped[Decimal | None] = mapped_column(_NUM)
    unit_ucum: Mapped[str] = mapped_column(String(64))
    source_ref: Mapped[str] = mapped_column(Text)


class CriteriaRuleRow(KBBase):
    """``kb.criteria_rule``."""

    __tablename__ = "criteria_rule"
    __table_args__ = (enum_check("criteria_set", CriteriaSet), enum_check("severity", Severity))
    release_id: Mapped[uuid.UUID] = _release_fk()
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    criteria_set: Mapped[str] = mapped_column(String(16))
    logic_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    severity: Mapped[str] = mapped_column(String(32))
    citation: Mapped[str] = mapped_column(Text)


class CrosswalkRow(KBBase):
    """``kb.crosswalk``."""

    __tablename__ = "crosswalk"
    release_id: Mapped[uuid.UUID] = _release_fk()
    snomed_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    atc_code: Mapped[str | None] = mapped_column(String(7))
    external_kb_id: Mapped[str | None] = mapped_column(String(128))
    mapped_by: Mapped[str] = mapped_column(Text)
    verified_by: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


#: Content table name in the bundle → ORM row class (fixed order; release first on insert).
CONTENT_ROWS: dict[str, type[KBBase]] = {
    "ingredients": IngredientRow,
    "products": ProductRow,
    "product_ingredients": ProductIngredientRow,
    "interactions": InteractionRow,
    "allergy_classes": AllergyClassRow,
    "drug_disease": DrugDiseaseRow,
    "renal_rules": RenalRuleRow,
    "hepatic_rules": HepaticRuleRow,
    "dose_limits": DoseLimitRow,
    "criteria_rules": CriteriaRuleRow,
    "crosswalk": CrosswalkRow,
}
