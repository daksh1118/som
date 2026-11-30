"""Check policy: the versioned, checksummed rule-engine configuration.

Everything a check needs that is not KB content goes here: severities assigned by the
engine, allow-lists, age bands, look-back windows and LOINC code sets. It is **not**
environment configuration. It is hashed into every result, so a past result can be
reproduced exactly from ``(input_hash, engine_version + policy_checksum, kb_release_id)``.

Every value in the default policy is TODO(clinical-review).
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from knowledge_base.domain import CriteriaSet, RuleAction, Severity
from knowledge_base.loader import parse_yaml
from services.common.config import ConfiguredThreshold
from services.common.errors import KBIntegrityError
from services.common.hashing import content_hash
from services.rule_engine.inputs import ActivityLabel, AllergyVerification

_RULES_DIR = Path(__file__).resolve().parents[2] / "knowledge_base" / "rules"
DEFAULT_POLICY_PATH = _RULES_DIR / "check_policy.yaml"
POLICY_SCHEMA_PATH = _RULES_DIR / "schemas" / "check_policy.schema.json"

Atc4 = Annotated[str, StringConstraints(pattern=r"^[A-Z]\d{2}[A-Z]{2}$")]


class _P(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AgeBands(_P):
    """Age boundaries mapping a patient to a KB dose-limit age group."""

    adult_from: ConfiguredThreshold
    older_adult_from: ConfiguredThreshold


class DuplicationPolicy(_P):
    """C01."""

    same_ingredient_severity: Severity
    same_atc4_severity: Severity
    #: ATC level-4 classes where co-prescribing several members is an intentional pattern.
    allowed_atc4_classes: tuple[Atc4, ...] = ()
    #: Ingredient pairs (any order) whose co-prescription is intentional.
    allowed_ingredient_pairs: tuple[tuple[str, str], ...] = ()
    source_ref: str


class InteractionPolicy(_P):
    """C02."""

    #: Evaluate pairs inside one product (an FDC's own ingredients). Default off: an FDC is an intended combination.
    include_intra_product_pairs: bool = False


class AllergyPolicy(_P):
    """C03."""

    direct_match_severity: Severity
    class_primary_severity: Severity
    class_cross_severity: Severity
    ignored_verification: tuple[AllergyVerification, ...]
    active_clinical_statuses: tuple[str, ...]
    source_ref: str


class RenalPolicy(_P):
    """C05."""

    creatinine_loinc: tuple[str, ...]
    weight_loinc: tuple[str, ...]
    creatinine_max_age: ConfiguredThreshold
    weight_max_age: ConfiguredThreshold
    action_severity: dict[RuleAction, Severity]
    accepted_observation_status: tuple[str, ...]
    source_ref: str


class DosePolicy(_P):
    """C07."""

    single_dose_severity: Severity
    daily_dose_severity: Severity
    cumulative_daily_severity: Severity
    source_ref: str


class SeverityModifier(_P):
    """Escalate a finding's severity by ``steps`` when a patient condition holds (S7)."""

    name: str
    condition: Annotated[str, StringConstraints(pattern=r"^(age_gte|egfr_lt)$")]
    threshold: ConfiguredThreshold
    steps: int = Field(ge=1, le=1)
    applies_to_checks: tuple[str, ...]


class OverrideReason(_P):
    """A coded override reason offered to clinicians (CDS Hooks ``overrideReasons``)."""

    code: Annotated[str, StringConstraints(pattern=r"^[a-z0-9\-]{2,64}$")]
    display: str


class CodeList(_P):
    """Condition codes by system (ICD-10 matched by prefix, SNOMED exactly)."""

    icd10: tuple[str, ...] = ()
    snomed: tuple[str, ...] = ()


class ConditionPolicy(_P):
    """C04 and condition matching used by C06/C08."""

    icd10_prefix_match: bool = True
    active_statuses: tuple[str, ...] = ("active", "recurrence", "relapse")
    source_ref: str


class Band(_P):
    """``points`` when value < max (or <= max if ``max_inclusive``); the last band has no max."""

    points: int = Field(ge=1, le=3)
    max: Decimal | None = None
    max_inclusive: bool = False


class HepaticPolicy(_P):
    """C06 Child-Pugh scoring."""

    liver_disease: CodeList
    ascites: CodeList
    encephalopathy: CodeList
    bilirubin_loinc: tuple[str, ...]
    albumin_loinc: tuple[str, ...]
    inr_loinc: tuple[str, ...]
    lab_max_age: ConfiguredThreshold
    bilirubin_umol_per_mg_dl: ConfiguredThreshold
    bilirubin_bands_mg_dl: tuple[Band, ...]
    albumin_bands_g_dl: tuple[Band, ...]
    inr_bands: tuple[Band, ...]
    #: Points when a coded ascites / encephalopathy condition is present (codes do not grade severity).
    condition_present_points: int = Field(ge=2, le=3)
    class_b_from: int
    class_c_from: int
    action_severity: dict[RuleAction, Severity]
    source_ref: str


class AcbPolicy(_P):
    """C09."""

    flag_score: ConfiguredThreshold
    severity: Severity
    source_ref: str


class QtPolicy(_P):
    """C10."""

    qtc_loinc: tuple[str, ...]
    qtc_threshold_ms: ConfiguredThreshold
    qtc_max_age: ConfiguredThreshold
    known_risk_count_flag: ConfiguredThreshold
    severity: Severity
    source_ref: str


class PregnancyPolicy(_P):
    """C12."""

    childbearing_age_from: ConfiguredThreshold
    childbearing_age_to: ConfiguredThreshold
    source_ref: str


class AwarePolicy(_P):
    """C13."""

    category_severity: dict[str, Severity]
    flag_categories: tuple[str, ...]
    antibiotic_atc_prefixes: tuple[str, ...]
    require_indication_for: tuple[ActivityLabel, ...]
    no_indication_severity: Severity
    source_ref: str


class PolypharmacyPolicy(_P):
    """C14."""

    polypharmacy_count: ConfiguredThreshold
    hyperpolypharmacy_count: ConfiguredThreshold
    severity: Severity
    source_ref: str


class PrioritisationPolicy(_P):
    """S7: severity modifiers, tiering, suppression and override reasons."""

    modifiers: tuple[SeverityModifier, ...] = ()
    #: Escalation never goes beyond this severity (the engine never invents a contraindication).
    escalation_cap: Severity = Severity.MAJOR
    #: Labels counted as "confirmed or draft" for the INTERRUPTIVE rule.
    interruptive_labels: tuple[ActivityLabel, ...]
    #: An interruptive card must involve at least one medicine being prescribed now...
    interruptive_requires_draft: bool = True
    #: ...except contraindicated findings among existing medicines, when this is true.
    interrupt_existing_contraindicated: bool = True
    #: Checks whose findings are contextual information only (never cards).
    info_only_checks: tuple[str, ...] = ("C14",)
    override_suppression_window: ConfiguredThreshold
    override_reasons: tuple[OverrideReason, ...] = Field(min_length=1)
    source_ref: str


class CheckPolicy(_P):
    """Root policy document (``knowledge_base/rules/check_policy.yaml``)."""

    version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.\-]+)?$")]
    label: str
    current_activity_labels: tuple[ActivityLabel, ...] = Field(min_length=1)
    age_bands: AgeBands
    duplication: DuplicationPolicy
    interaction: InteractionPolicy
    allergy: AllergyPolicy
    renal: RenalPolicy
    dose: DosePolicy
    prioritisation: PrioritisationPolicy
    conditions: ConditionPolicy
    hepatic: HepaticPolicy
    acb: AcbPolicy
    qt: QtPolicy
    pregnancy: PregnancyPolicy
    aware: AwarePolicy
    polypharmacy: PolypharmacyPolicy


class LoadedPolicy(_P):
    """A policy plus the checksum of its canonical form."""

    policy: CheckPolicy
    checksum: str


def load_policy(path: Path = DEFAULT_POLICY_PATH) -> LoadedPolicy:
    """Parse and checksum a policy file.

    Raises:
        KBIntegrityError: if the file is missing or invalid.
    """
    if not path.is_file():
        raise KBIntegrityError("Check policy file not found", [path.name])
    try:
        policy = CheckPolicy.model_validate(parse_yaml(path.read_text(encoding="utf-8")))
    except ValidationError as exc:
        raise KBIntegrityError(
            "Check policy failed validation",
            [f"{'/'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()],
        ) from exc
    return LoadedPolicy(policy=policy, checksum=content_hash(policy.model_dump(mode="python")))


def threshold_days(t: ConfiguredThreshold) -> Decimal:
    """Value of a day-valued threshold (unit must be ``d``)."""
    if t.unit != "d":
        raise KBIntegrityError("Threshold must be in days", [t.source_ref])
    return t.value


def render_policy_schema() -> str:
    """Deterministic JSON Schema text for the policy file (generated from :class:`CheckPolicy`)."""
    schema = CheckPolicy.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://som.health/schemas/check_policy.schema.json"
    schema["description"] = "Generated from services/rule_engine/policy.py — regenerate with: som-kb schema --write"
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def observation_codes(loaded: LoadedPolicy, registry: object | None = None) -> tuple[str, ...]:
    """Every LOINC code a check may read: policy codes plus the active KB's lab–drug rules."""
    pol = loaded.policy
    codes = {*pol.renal.creatinine_loinc, *pol.renal.weight_loinc, *pol.hepatic.bilirubin_loinc,
             *pol.hepatic.albumin_loinc, *pol.hepatic.inr_loinc, *pol.qt.qtc_loinc, "82810-3"}
    try:
        kb = registry.current() if registry is not None else None  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 (KB not loaded: policy codes only)
        kb = None
    if kb is not None:
        for rule in kb.criteria_by_set.get(CriteriaSet.LAB_DRUG, ()):
            codes.update(rule.logic_json.get("loinc", ()))
    return tuple(sorted(codes))
