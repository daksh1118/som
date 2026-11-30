"""Shared pure helpers for Phase 6 checks: condition matching, lab selection, criteria lookup."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from knowledge_base.criteria import CodeRef, Logic, parse_logic
from knowledge_base.domain import CriteriaRule, CriteriaSet
from knowledge_base.memory import InMemoryKB
from services.normalizer.units import Quantity, UnsupportedUnitError, convert, is_count_unit
from services.rule_engine.inputs import Condition, EngineInput, Hierarchy
from services.rule_engine.policy import CheckPolicy, CodeList

ICD10 = "http://hl7.org/fhir/sid/icd-10"
SNOMED = "http://snomed.info/sct"


def _icd(code: str) -> str:
    return code.replace(".", "").upper()


def active_conditions(inp: EngineInput, policy: CheckPolicy) -> list[Condition]:
    """Conditions whose clinical status counts as active."""
    return [c for c in inp.patient.conditions if c.clinical_status in policy.conditions.active_statuses]


def code_matches(policy: CheckPolicy, system: str, code: str, cond: Condition) -> bool:
    """ICD-10 by category prefix (policy); SNOMED by subsumption when the condition carries its
    ancestors (terminology service, S4), else exactly; other systems exactly."""
    if cond.system != system:
        return False
    if system == ICD10 and policy.conditions.icd10_prefix_match:
        return _icd(cond.code).startswith(_icd(code))
    if system == SNOMED and code in cond.ancestors:
        return True
    return cond.code == code


def hierarchy_reasons(conds: Iterable[Condition]) -> list[str]:
    """A reason when SNOMED subsumption was wanted but unavailable (terminology down, nothing cached).

    Exact matches still apply; broader KB concepts may have been missed, so the check is PARTIAL.
    """
    n = sum(1 for c in conds if c.system == SNOMED and c.hierarchy is Hierarchy.UNAVAILABLE)
    if not n:
        return []
    return [f"SNOMED hierarchy unavailable for {n} condition(s): only exact condition codes were matched."]


def matching_conditions(policy: CheckPolicy, conds: Iterable[Condition], refs: Iterable[CodeRef]) -> list[Condition]:
    """Conditions matching any of ``refs``."""
    rs = list(refs)
    return [c for c in conds if any(code_matches(policy, r.system, r.code, c) for r in rs)]


def in_code_list(policy: CheckPolicy, conds: Iterable[Condition], codes: CodeList) -> list[Condition]:
    """Conditions in a policy code list."""
    refs = [CodeRef(system=ICD10, code=c) for c in codes.icd10] + [CodeRef(system=SNOMED, code=c) for c in codes.snomed]
    return matching_conditions(policy, conds, refs)


@dataclass(frozen=True, slots=True)
class LabValue:
    """A lab value converted to the requested unit."""

    value: Decimal
    effective: dt.datetime
    code: str


def latest_lab(
    inp: EngineInput, codes: Iterable[str], max_age_days: Decimal, unit: str, accepted_status: Iterable[str]
) -> tuple[LabValue | None, str | None]:
    """Most recent usable result (accepted status, not future, within window), converted to ``unit``.

    Returns (value, None) or (None, reason).
    """
    code_set, statuses = set(codes), set(accepted_status)
    window = dt.timedelta(days=float(max_age_days))
    candidates = [o for o in inp.patient.observations if o.code in code_set]
    usable: list[LabValue] = []
    for o in candidates:
        if o.status not in statuses or o.effective > inp.as_of or inp.as_of - o.effective > window:
            continue
        try:
            value = (
                o.value.value
                if (is_count_unit(o.value.unit) and is_count_unit(unit))
                else convert(Quantity(value=o.value.value, unit=o.value.unit), unit).value
            )
        except UnsupportedUnitError:
            continue
        usable.append(LabValue(value, o.effective, o.code))
    if not usable:
        state = "stale or unusable" if candidates else "missing"
        return None, f"no usable result for LOINC {'/'.join(sorted(code_set))} within {max_age_days} days ({state})"
    return max(usable, key=lambda v: (v.effective, v.value)), None


_PARSED: dict[str, dict[CriteriaSet, tuple[tuple[CriteriaRule, Logic], ...]]] = {}


def criteria(kb: InMemoryKB, *sets: CriteriaSet) -> list[tuple[CriteriaRule, Logic]]:
    """Criteria rules of the given sets with parsed logic (validated at import; parsed once per KB release)."""
    per_kb = _PARSED.get(kb.info.checksum)
    if per_kb is None:
        _PARSED.clear()  # one release in memory at a time
        per_kb = _PARSED[kb.info.checksum] = {
            cs: tuple((r, parse_logic(r.criteria_set, r.logic_json)) for r in kb.criteria_by_set.get(cs, ()))
            for cs in CriteriaSet
        }
    return [item for s in sets for item in per_kb[s]]
