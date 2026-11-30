"""C09 anticholinergic burden (ACB) and C10 QT-prolongation burden.

C09: sum of KB ACB scores over **distinct** current ingredients (an ingredient counted once
even if in two products). Ingredients absent from the scale score 0, per the scale's
definition. Flag at ≥ policy threshold (3). The total is always reported as a note.

C10: count distinct current ingredients in the KB ``known_risk`` category. Flag if count ≥ 2
(policy), or count ≥ 1 and the latest QTc > threshold. With exactly one known-risk drug
and no usable QTc, the second branch can't be evaluated → PARTIAL.
"""

from __future__ import annotations

from collections import defaultdict

from knowledge_base.criteria import IngredientScore, QtCategory
from knowledge_base.domain import CriteriaSet
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.checks.helpers import criteria, latest_lab
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.policy import threshold_days
from services.rule_engine.results import CheckCode, CheckResult, Finding


def _by_ingredient(meds: tuple[MedicationEntry, ...]) -> defaultdict[str, list[MedicationEntry]]:
    out: defaultdict[str, list[MedicationEntry]] = defaultdict(list)
    for m in meds:
        for iid in m.ingredient_ids:
            out[iid].append(m)
    return out


def evaluate_acb(ctx: CheckContext) -> CheckResult:
    """C09."""
    scope = med_scope(ctx)
    pol = ctx.policy.acb
    by_ing = _by_ingredient(scope.meds)
    scores = {
        lg.ingredient_id: (lg.score, r)
        for r, lg in criteria(ctx.kb, CriteriaSet.ACB)
        if isinstance(lg, IngredientScore)
    }
    contributing = {iid: scores[iid] for iid in by_ing if iid in scores and scores[iid][0] > 0}
    total = sum(s for s, _ in contributing.values())
    note = f"ACB score {total}" + (
        f" ({', '.join(f'{ingredient_name(ctx.kb, i)} {s}' for i, (s, _) in sorted(contributing.items()))})"
        if contributing
        else ""
    )
    findings: list[Finding] = []
    if total >= pol.flag_score.value:
        meds = {m.entry_id: m for i in contributing for m in by_ing[i]}
        findings.append(
            make_finding(
                CheckCode.C09,
                "acb_burden",
                pol.severity,
                f"Anticholinergic burden score {total} (flag at {pol.flag_score.value:f}) "
                f"across {len(contributing)} ingredient(s)",
                meds.values(),
                contributing,
                rule_ref="policy:acb.flag_score",
                source_ref="; ".join(sorted({r.citation for _, r in contributing.values()})),
                details={"total": total, "scores": {i: s for i, (s, _) in contributing.items()}},
            )
        )
    return result(CheckCode.C09, findings, scope.reasons, notes=[note])


def evaluate_qt(ctx: CheckContext) -> CheckResult:
    """C10."""
    scope = med_scope(ctx)
    pol = ctx.policy.qt
    by_ing = _by_ingredient(scope.meds)
    cats = {
        lg.ingredient_id: (lg.category, r) for r, lg in criteria(ctx.kb, CriteriaSet.QT) if isinstance(lg, QtCategory)
    }
    known = sorted(i for i in by_ing if cats.get(i, ("", None))[0] == "known_risk")
    reasons = list(scope.reasons)
    findings: list[Finding] = []
    if not known:
        return result(CheckCode.C10, findings, reasons)
    meds = {m.entry_id: m for i in known for m in by_ing[i]}
    source = "; ".join(sorted({cats[i][1].citation for i in known}))
    names = ", ".join(ingredient_name(ctx.kb, i) for i in known)
    if len(known) >= pol.known_risk_count_flag.value:
        findings.append(
            make_finding(
                CheckCode.C10,
                "qt_multiple_known_risk",
                pol.severity,
                f"QT risk: {len(known)} known-risk medicines ({names})",
                meds.values(),
                known,
                rule_ref="policy:qt.known_risk_count_flag",
                source_ref=source,
                details={"count": len(known)},
            )
        )
        return result(CheckCode.C10, findings, reasons)
    if not ctx.inp.patient.labs_available:
        reasons.append("Laboratory/ECG results unavailable: QTc not assessed.")
        return result(CheckCode.C10, findings, reasons)
    qtc, why = latest_lab(
        ctx.inp, pol.qtc_loinc, threshold_days(pol.qtc_max_age), "ms", ctx.policy.renal.accepted_observation_status
    )
    if qtc is None:
        reasons.append(f"QTc not assessed: {why}")
    elif qtc.value > pol.qtc_threshold_ms.value:
        findings.append(
            make_finding(
                CheckCode.C10,
                "qt_known_risk_with_long_qtc",
                pol.severity,
                f"QT risk: {names} with QTc {qtc.value.normalize():f} ms (> {pol.qtc_threshold_ms.value:f})",
                meds.values(),
                known,
                rule_ref="policy:qt.qtc_threshold_ms",
                source_ref=source,
                details={"count": len(known), "qtc_ms": str(qtc.value), "qtc_date": qtc.effective.isoformat()},
            )
        )
    return result(CheckCode.C10, findings, reasons)
