"""C08 Older-adult criteria: Beers 2023, STOPP v3, START v3 encoded as data (knowledge_base/criteria.py).

Applies from the policy's older-adult age (65). Age unknown → NOT_PERFORMED. Younger
patients → PERFORMED, not applicable. Rules needing conditions or eGFR are skipped with a
reason when those inputs are unavailable (PARTIAL). START findings are *potential
omissions*: they name the condition and the drugs that are absent, and involve no medicine.
"""

from __future__ import annotations

from collections import defaultdict

from knowledge_base.criteria import (
    ConditionWithoutDrug,
    DrugWithCondition,
    DrugWithEgfrBelow,
    DuplicateClass,
    IngredientInOlderAdult,
)
from knowledge_base.domain import CriteriaSet
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.checks.c05_renal import current_egfr
from services.rule_engine.checks.helpers import active_conditions, criteria, hierarchy_reasons, matching_conditions
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C08
SETS = (CriteriaSet.BEERS_2023, CriteriaSet.STOPP_V3, CriteriaSet.START_V3)


def evaluate(ctx: CheckContext) -> CheckResult:  # noqa: PLR0912
    """Apply explicit older-adult criteria."""
    scope = med_scope(ctx)
    age = ctx.inp.patient.age_years
    older = ctx.policy.age_bands.older_adult_from.value
    if age is None:
        return result(CODE, [], [*scope.reasons, "Age unknown: older-adult criteria not applied."], not_performed=True)
    if age < older:
        return result(CODE, [], scope.reasons, notes=[f"Not applicable: age below {older}."])
    reasons = list(scope.reasons)
    patient = ctx.inp.patient
    conds = active_conditions(ctx.inp, ctx.policy) if patient.conditions_available else []
    reasons.extend(hierarchy_reasons(conds))
    egfr = current_egfr(ctx.inp, ctx.policy)
    by_ing: defaultdict[str, list[MedicationEntry]] = defaultdict(list)
    for m in scope.meds:
        for iid in m.ingredient_ids:
            by_ing[iid].append(m)
    findings: list[Finding] = []
    for rule, logic in criteria(ctx.kb, *SETS):
        kind = f"{rule.criteria_set.value}_{logic.type}"
        ref = f"kb:criteria:{rule.id}"
        if isinstance(logic, IngredientInOlderAdult):
            for iid in logic.ingredient_ids:
                for med in by_ing.get(iid, []):
                    findings.append(  # noqa: PERF401 (explicit loop reads better here)
                        make_finding(
                            CODE,
                            kind,
                            rule.severity,
                            f"Older adult ({rule.criteria_set.value}): {ingredient_name(ctx.kb, iid)} in {med.display}",
                            [med],
                            [iid],
                            rule_ref=ref,
                            source_ref=rule.citation,
                            details={"rationale": logic.rationale},
                        )
                    )
        elif isinstance(logic, DuplicateClass):
            members = {
                iid: meds
                for iid, meds in by_ing.items()
                if (ing := ctx.kb.ingredients.get(iid)) and ing.atc_level4 == logic.atc_level4
            }
            entries = {m.entry_id: m for meds in members.values() for m in meds}
            if len(entries) >= 2:
                findings.append(
                    make_finding(
                        CODE,
                        kind,
                        rule.severity,
                        f"Older adult ({rule.criteria_set.value}): duplicate {logic.atc_level4} class "
                        f"in {len(entries)} medicines",
                        entries.values(),
                        members,
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"atc_level4": logic.atc_level4},
                    )
                )
        elif isinstance(logic, DrugWithCondition):
            current = [(iid, m) for iid in logic.ingredient_ids for m in by_ing.get(iid, [])]
            if not current:
                continue
            if not patient.conditions_available:
                reasons.append(f"{rule.id}: conditions unavailable")
                continue
            hits = matching_conditions(ctx.policy, conds, logic.conditions)
            for iid, med in current if hits else []:
                findings.append(
                    make_finding(
                        CODE,
                        kind,
                        rule.severity,
                        f"Older adult ({rule.criteria_set.value}): {ingredient_name(ctx.kb, iid)} "
                        f"with condition {hits[0].code}",
                        [med],
                        [iid],
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"condition_code": hits[0].code},
                    )
                )
        elif isinstance(logic, DrugWithEgfrBelow):
            current = [(iid, m) for iid in logic.ingredient_ids for m in by_ing.get(iid, [])]
            if not current:
                continue
            if egfr is None:
                reasons.append(f"{rule.id}: eGFR not available")
                continue
            for iid, med in current if egfr < logic.egfr_below else []:
                findings.append(
                    make_finding(
                        CODE,
                        kind,
                        rule.severity,
                        f"Older adult ({rule.criteria_set.value}): {ingredient_name(ctx.kb, iid)} with eGFR {egfr}",
                        [med],
                        [iid],
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"egfr": str(egfr), "egfr_below": str(logic.egfr_below)},
                    )
                )
        elif isinstance(logic, ConditionWithoutDrug):
            if not patient.conditions_available:
                reasons.append(f"{rule.id}: conditions unavailable")
                continue
            hits = matching_conditions(ctx.policy, conds, logic.conditions)
            if hits and not any(i in by_ing for i in logic.any_of_ingredient_ids):
                names = ", ".join(ingredient_name(ctx.kb, i) for i in logic.any_of_ingredient_ids)
                findings.append(
                    make_finding(
                        CODE,
                        kind,
                        rule.severity,
                        f"Potential omission (START): condition {hits[0].code} without {names}",
                        [],
                        logic.any_of_ingredient_ids,
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"condition_code": hits[0].code},
                    )
                )
    return result(CODE, findings, reasons)
