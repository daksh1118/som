"""C04 Drug–disease contraindication.

Every KB drug–disease rule of every current ingredient is matched against the patient's
active conditions (ICD-10 by category prefix per policy, so rule K25 matches K25.3; SNOMED by
subsumption via the terminology service, or exactly when it is not configured). Terminology
down with no cached map → PARTIAL. Conditions that could not be fetched → NOT_PERFORMED.
No conditions on file → PERFORMED with a note (absence of records is not reassurance).
"""

from __future__ import annotations

from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.checks.helpers import active_conditions, code_matches, hierarchy_reasons
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C04
NO_CONDITIONS_NOTE = "No active conditions on file; absence of records does not confirm absence of disease."


def evaluate(ctx: CheckContext) -> CheckResult:
    """Match current ingredients' drug–disease rules against active conditions."""
    scope = med_scope(ctx)
    targets = [
        (m, iid, rule)
        for m in scope.meds
        for iid in m.ingredient_ids
        for rule in ctx.kb.drug_disease_by_ingredient.get(iid, ())
    ]
    if not targets:
        return result(CODE, [], scope.reasons)
    if not ctx.inp.patient.conditions_available:
        return result(CODE, [], [*scope.reasons, "Patient conditions unavailable."], not_performed=True)
    conds = active_conditions(ctx.inp, ctx.policy)
    findings: list[Finding] = []
    for med, iid, rule in targets:
        hits = [c for c in conds if code_matches(ctx.policy, rule.condition_code_system.value, rule.condition_code, c)]
        if not hits:
            continue
        findings.append(
            make_finding(
                CODE,
                "drug_disease",
                rule.severity,
                f"{ingredient_name(ctx.kb, iid).capitalize()} ({med.display}) with recorded condition {hits[0].code}",
                [med],
                [iid],
                rule_ref=f"kb:drug_disease:{iid}:{rule.condition_code}",
                source_ref=rule.source_ref,
                details={
                    "condition_code": hits[0].code,
                    "condition_system": hits[0].system,
                    "rule_condition_code": rule.condition_code,
                    "note": rule.note,
                },
            )
        )
    notes = [NO_CONDITIONS_NOTE] if not conds else []
    return result(CODE, findings, [*scope.reasons, *hierarchy_reasons(conds)], notes=notes)
