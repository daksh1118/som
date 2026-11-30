"""C03 Drug–allergy.

Each relevant allergy (clinical status active, verification not refuted/entered-in-error)
is compared with every ingredient of every current medicine:

* **direct**: the allergen ingredient *is* the medicine's ingredient;
* **class**: the medicine's ingredient is a *primary* member of an allergen class (the
  allergy names the class, or the allergen ingredient is a primary member of it);
* **cross-reactivity**: the medicine's ingredient is a *cross* member of such a class.
  Per specification this is a warning, not a contraindication.

The most severe match per (allergy, medicine, ingredient) is reported. Allergy data that
is unavailable makes the check NOT_PERFORMED. Allergies that can't be mapped to the KB
make it PARTIAL. An empty allergy list is reported as a note, never as reassurance.
"""

from __future__ import annotations

from knowledge_base.domain import CrossReactivity, Severity
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.inputs import Allergy, AllergyHistory
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C03

NO_RECORDS_NOTE = "No allergy records on file; absence of records does not confirm absence of allergies."


def _allergen_classes(ctx: CheckContext, allergy: Allergy) -> set[str]:
    classes: set[str] = set()
    if allergy.allergy_class_code:
        classes.add(allergy.allergy_class_code)
    if allergy.ingredient_id:
        classes |= {
            a.allergy_class_code
            for a in ctx.kb.allergy_classes_by_ingredient.get(allergy.ingredient_id, ())
            if a.cross_reactivity_level is CrossReactivity.PRIMARY
        }
    return classes


def _match(ctx: CheckContext, allergy: Allergy, classes: set[str], iid: str) -> tuple[str, Severity, str] | None:
    """(kind, severity, rule_ref) of the most severe match, or None."""
    pol = ctx.policy.allergy
    if allergy.ingredient_id == iid:
        return "allergy_direct", pol.direct_match_severity, "policy:allergy.direct"
    best: tuple[str, Severity, str] | None = None
    for membership in ctx.kb.allergy_classes_by_ingredient.get(iid, ()):
        if membership.allergy_class_code not in classes:
            continue
        if membership.cross_reactivity_level is CrossReactivity.PRIMARY:
            cand = ("allergy_class", pol.class_primary_severity, f"kb:allergy_class:{membership.allergy_class_code}")
        else:
            cand = (
                "allergy_cross_reactivity",
                pol.class_cross_severity,
                f"kb:allergy_class:{membership.allergy_class_code}",
            )
        if best is None or (cand[1].rank, cand[2]) < (best[1].rank, best[2]):
            best = cand
    return best


def evaluate(ctx: CheckContext) -> CheckResult:
    """Compare current medicines' ingredients with the patient's allergies."""
    patient = ctx.inp.patient
    pol = ctx.policy.allergy
    if patient.allergy_history is AllergyHistory.UNAVAILABLE:
        return result(CODE, [], ["Allergy history unavailable."], not_performed=True)

    scope = med_scope(ctx)
    reasons = list(scope.reasons)
    notes: list[str] = []
    relevant = [
        a
        for a in patient.allergies
        if a.verification not in pol.ignored_verification and a.clinical_status in pol.active_clinical_statuses
    ]
    unmapped = [a for a in relevant if not a.mapped]
    if unmapped:
        reasons.append(
            f"{len(unmapped)} allergy record(s) not mapped to the knowledge base: "
            + ", ".join(sorted(a.record_id for a in unmapped))
        )
    if patient.allergy_history is AllergyHistory.AVAILABLE and not patient.allergies:
        notes.append(NO_RECORDS_NOTE)

    findings: list[Finding] = []
    for allergy in (a for a in relevant if a.mapped):
        classes = _allergen_classes(ctx, allergy)
        for med in scope.meds:
            for iid in med.ingredient_ids:
                hit = _match(ctx, allergy, classes, iid)
                if hit is None:
                    continue
                kind, severity, rule_ref = hit
                label = {
                    "allergy_direct": "Allergy",
                    "allergy_class": "Class allergy",
                    "allergy_cross_reactivity": "Possible cross-reactivity",
                }[kind]
                allergen = allergy.ingredient_id and ingredient_name(ctx.kb, allergy.ingredient_id)
                findings.append(
                    make_finding(
                        CODE,
                        kind,
                        severity,
                        f"{label}: {ingredient_name(ctx.kb, iid)} in {med.display} "
                        f"(recorded allergy: {allergen or allergy.allergy_class_code})",
                        [med],
                        [iid],
                        rule_ref=f"{rule_ref}:{allergy.record_id}",
                        source_ref=pol.source_ref,
                        details={
                            "allergy_record_id": allergy.record_id,
                            "verification": allergy.verification.value,
                            "criticality": allergy.criticality.value if allergy.criticality else None,
                            "allergen_ingredient_id": allergy.ingredient_id,
                            "allergen_class_codes": sorted(classes),
                        },
                    )
                )
    return result(CODE, findings, reasons, notes=notes)
