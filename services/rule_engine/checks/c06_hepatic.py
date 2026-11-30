"""C06 Hepatic dose check (Child-Pugh).

Computed only when chronic liver disease is recorded (policy code list); otherwise hepatic
rules are not applied, and a note says so.

Components: bilirubin, albumin and INR (latest within the look-back, unit-converted) plus
coded ascites / encephalopathy. Codes don't grade severity, so presence scores
``condition_present_points``, and absence scores 1 when conditions are available.

Missing components → the score is a range (missing items count 1–3). The check is
PARTIAL ("incomplete"), and only rules for the **lowest possible class** are applied
(definite), with the possible class range stated.
"""

from __future__ import annotations

from decimal import Decimal

from knowledge_base.domain import ChildPughClass, HepaticRule
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.checks.helpers import active_conditions, hierarchy_reasons, in_code_list, latest_lab
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.policy import Band, threshold_days
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C06


def points(value: Decimal, bands: tuple[Band, ...]) -> int:
    """Child-Pugh points for a value given ordered bands."""
    for b in bands:
        if b.max is None or value < b.max or (b.max_inclusive and value == b.max):
            return b.points
    return bands[-1].points


def child_pugh_class(score: int, b_from: int, c_from: int) -> ChildPughClass:
    """Class from total score."""
    if score >= c_from:
        return ChildPughClass.C
    if score >= b_from:
        return ChildPughClass.B
    return ChildPughClass.A


def _bilirubin_mg_dl(ctx: CheckContext) -> tuple[Decimal | None, str | None]:
    pol = ctx.policy.hepatic
    status = ctx.policy.renal.accepted_observation_status
    days = threshold_days(pol.lab_max_age)
    lab, reason = latest_lab(ctx.inp, pol.bilirubin_loinc, days, "mg/dL", status)
    if lab is not None:
        return lab.value, None
    umol, _ = latest_lab(ctx.inp, pol.bilirubin_loinc, days, "umol/L", status)
    if umol is not None:
        return umol.value / pol.bilirubin_umol_per_mg_dl.value, None
    return None, reason


def evaluate(ctx: CheckContext) -> CheckResult:
    """Compare current hepatically-handled medicines with the patient's Child-Pugh class."""
    scope = med_scope(ctx)
    pol = ctx.policy.hepatic
    targets: list[tuple[MedicationEntry, str, HepaticRule]] = [
        (m, iid, r)
        for m in scope.meds
        for iid in m.ingredient_ids
        for r in ctx.kb.hepatic_rules_by_ingredient.get(iid, ())
    ]
    if not targets:
        return result(CODE, [], scope.reasons)
    patient = ctx.inp.patient
    if not patient.conditions_available:
        return result(
            CODE,
            [],
            [*scope.reasons, "Patient conditions unavailable: liver disease status unknown."],
            not_performed=True,
        )
    conds = active_conditions(ctx.inp, ctx.policy)
    if not in_code_list(ctx.policy, conds, pol.liver_disease):
        return result(
            CODE,
            [],
            [*scope.reasons, *hierarchy_reasons(conds)],
            notes=["No chronic liver disease recorded; Child-Pugh not computed and hepatic rules not applied."],
        )
    if not patient.labs_available:
        return result(
            CODE, [], [*scope.reasons, "Laboratory results unavailable: Child-Pugh not computed."], not_performed=True
        )

    status = ctx.policy.renal.accepted_observation_status
    days = threshold_days(pol.lab_max_age)
    components: dict[str, int | None] = {}
    reasons = [*scope.reasons, *hierarchy_reasons(conds)]
    bili, r = _bilirubin_mg_dl(ctx)
    components["bilirubin"] = points(bili, pol.bilirubin_bands_mg_dl) if bili is not None else None
    alb_lab, r2 = latest_lab(ctx.inp, pol.albumin_loinc, days, "g/dL", status)
    components["albumin"] = points(alb_lab.value, pol.albumin_bands_g_dl) if alb_lab else None
    inr_lab, r3 = latest_lab(ctx.inp, pol.inr_loinc, days, "1", status)
    components["inr"] = points(inr_lab.value, pol.inr_bands) if inr_lab else None
    components["ascites"] = pol.condition_present_points if in_code_list(ctx.policy, conds, pol.ascites) else 1
    components["encephalopathy"] = (
        pol.condition_present_points if in_code_list(ctx.policy, conds, pol.encephalopathy) else 1
    )
    missing = [k for k, v in components.items() if v is None]
    known = sum(v for v in components.values() if v is not None)
    lo, hi = known + len(missing), known + 3 * len(missing)
    cls_lo = child_pugh_class(lo, pol.class_b_from, pol.class_c_from)
    cls_hi = child_pugh_class(hi, pol.class_b_from, pol.class_c_from)
    if missing:
        detail = "; ".join(x for x in (r, r2, r3) if x)
        reasons.append(
            f"Child-Pugh incomplete (missing: {', '.join(missing)}); score {lo}–{hi}, "
            f"class {cls_lo.value}–{cls_hi.value}. Only class-{cls_lo.value} rules applied. {detail}".strip()
        )

    findings: list[Finding] = []
    for med, iid, rule in targets:
        if rule.child_pugh_class is not cls_lo:
            continue
        findings.append(
            make_finding(
                CODE,
                f"hepatic_{rule.action.value}",
                pol.action_severity[rule.action],
                f"Hepatic: {ingredient_name(ctx.kb, iid)} ({med.display}) with Child-Pugh class {cls_lo.value}"
                f"{'' if not missing else ' (at least)'} — KB advises {rule.action.value}",
                [med],
                [iid],
                rule_ref=f"kb:hepatic_rule:{iid}:{rule.child_pugh_class.value}",
                source_ref=rule.source_ref,
                details={
                    "child_pugh_class": cls_lo.value,
                    "score_min": lo,
                    "score_max": hi,
                    "incomplete": bool(missing),
                    "components": components,
                    "action": rule.action.value,
                    "note": rule.note,
                    "bilirubin_mg_dl": None if bili is None else str(bili.quantize(Decimal("0.01"))),
                },
            )
        )
    return result(CODE, findings, reasons)
