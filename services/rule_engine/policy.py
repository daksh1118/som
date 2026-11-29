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

from knowledge_base.domain import RuleAction, Severity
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
