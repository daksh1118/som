"""C11 lab–drug, C12 pregnancy / lactation, C13 antimicrobial stewardship, C14 polypharmacy burden."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from knowledge_base.criteria import AwareCategory, DrugWithEgfrBelow, LabMissing, LabThreshold, PregnancyCategory
from knowledge_base.domain import CriteriaSet
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.checks.c05_renal import current_egfr
from services.rule_engine.checks.helpers import criteria, latest_lab
from services.rule_engine.inputs import MedicationEntry, Sex
from services.rule_engine.results import CheckCode, CheckResult, Finding


def _by_ingredient(meds: tuple[MedicationEntry, ...]) -> defaultdict[str, list[MedicationEntry]]:
    out: defaultdict[str, list[MedicationEntry]] = defaultdict(list)
    for m in meds:
        for iid in m.ingredient_ids:
            out[iid].append(m)
    return out


# ------------------------------------------------------------------ C11


def evaluate_lab_drug(ctx: CheckContext) -> CheckResult:
    """KB lab–drug rules: threshold crossed, monitoring missing, or drug with low eGFR."""
    scope = med_scope(ctx)
    by_ing = _by_ingredient(scope.meds)
    status = ctx.policy.renal.accepted_observation_status
    reasons = list(scope.reasons)
    findings: list[Finding] = []
    applicable = [
        (r, lg)
        for r, lg in criteria(ctx.kb, CriteriaSet.LAB_DRUG)
        if isinstance(lg, (LabThreshold, LabMissing, DrugWithEgfrBelow)) and any(i in by_ing for i in lg.ingredient_ids)
    ]
    if applicable and not ctx.inp.patient.labs_available:
        return result(CheckCode.C11, [], [*reasons, "Laboratory results unavailable."], not_performed=True)
    egfr = current_egfr(ctx.inp, ctx.policy)
    for rule, lg in applicable:
        meds = {m.entry_id: m for i in lg.ingredient_ids for m in by_ing.get(i, [])}
        ings = [i for i in lg.ingredient_ids if i in by_ing]
        names = ", ".join(ingredient_name(ctx.kb, i) for i in ings)
        ref = f"kb:criteria:{rule.id}"
        if isinstance(lg, LabThreshold):
            lab, why = latest_lab(ctx.inp, lg.loinc, Decimal(lg.max_age_days), lg.unit, status)
            if lab is None:
                reasons.append(f"{rule.id}: {why}")
                continue
            crossed = lab.value > lg.threshold if lg.comparator == "gt" else lab.value < lg.threshold
            if crossed:
                sign = ">" if lg.comparator == "gt" else "<"
                findings.append(
                    make_finding(
                        CheckCode.C11,
                        "lab_threshold",
                        rule.severity,
                        f"Lab: {names} with LOINC {lab.code} = {lab.value.normalize():f} {lg.unit} "
                        f"({sign} {lg.threshold:f})",
                        meds.values(),
                        ings,
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={
                            "loinc": lab.code,
                            "value": str(lab.value),
                            "unit": lg.unit,
                            "threshold": str(lg.threshold),
                            "comparator": lg.comparator,
                            "date": lab.effective.isoformat(),
                        },
                    )
                )
        elif isinstance(lg, LabMissing):
            lab, _ = latest_lab(ctx.inp, lg.loinc, Decimal(lg.max_age_days), "1", status)
            if lab is None:
                findings.append(
                    make_finding(
                        CheckCode.C11,
                        "lab_monitoring_missing",
                        rule.severity,
                        f"Monitoring: no LOINC {'/'.join(lg.loinc)} result in {lg.max_age_days} days for {names}",
                        meds.values(),
                        ings,
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"loinc": list(lg.loinc), "max_age_days": lg.max_age_days},
                    )
                )
        elif isinstance(lg, DrugWithEgfrBelow):
            if egfr is None:
                reasons.append(f"{rule.id}: eGFR not available")
            elif egfr < lg.egfr_below:
                findings.append(
                    make_finding(
                        CheckCode.C11,
                        "lab_drug_egfr",
                        rule.severity,
                        f"Lab: {names} with eGFR {egfr} (< {lg.egfr_below:f})",
                        meds.values(),
                        ings,
                        rule_ref=ref,
                        source_ref=rule.citation,
                        details={"egfr": str(egfr)},
                    )
                )
    return result(CheckCode.C11, findings, reasons)


# ------------------------------------------------------------------ C12


def evaluate_pregnancy(ctx: CheckContext) -> CheckResult:
    """Pregnancy / lactation flags when the status is known; unknown status in a possibly
    pregnant / lactating patient makes the check PARTIAL (never silent)."""
    scope = med_scope(ctx)
    p = ctx.inp.patient
    pol = ctx.policy.pregnancy
    by_ing = _by_ingredient(scope.meds)
    reasons = list(scope.reasons)
    findings: list[Finding] = []
    if p.sex is Sex.MALE:
        return result(CheckCode.C12, [], reasons, notes=["Not applicable (male)."])
    in_band = p.age_years is None or pol.childbearing_age_from.value <= p.age_years <= pol.childbearing_age_to.value
    for cset, status, label in (
        (CriteriaSet.PREGNANCY, p.pregnant, "pregnancy"),
        (CriteriaSet.LACTATION, p.lactating, "lactation"),
    ):
        rules = [
            (r, lg)
            for r, lg in criteria(ctx.kb, cset)
            if isinstance(lg, PregnancyCategory) and lg.ingredient_id in by_ing
        ]
        if not rules:
            continue
        if status is None:
            if in_band:
                reasons.append(f"{label.capitalize()} status unknown: {len(rules)} {label} rule(s) not evaluated.")
            continue
        if not status:
            continue
        for rule, lg in rules:
            for med in by_ing[lg.ingredient_id]:
                findings.append(  # noqa: PERF401
                    make_finding(
                        CheckCode.C12,
                        f"{label}_{lg.category}",
                        rule.severity,
                        f"{label.capitalize()}: {ingredient_name(ctx.kb, lg.ingredient_id)} in {med.display} "
                        f"— KB: {lg.category}",
                        [med],
                        [lg.ingredient_id],
                        rule_ref=f"kb:criteria:{rule.id}",
                        source_ref=rule.citation,
                        details={"category": lg.category, "note": lg.note},
                    )
                )
    return result(CheckCode.C12, findings, reasons)


# ------------------------------------------------------------------ C13


def evaluate_aware(ctx: CheckContext) -> CheckResult:
    """WHO AWaRe: flag Watch / Reserve antibiotics; antibiotics ordered without an indication."""
    scope = med_scope(ctx)
    pol = ctx.policy.aware
    cats = {
        lg.ingredient_id: (lg.category, r)
        for r, lg in criteria(ctx.kb, CriteriaSet.AWARE)
        if isinstance(lg, AwareCategory)
    }
    reasons = list(scope.reasons)
    findings: list[Finding] = []
    for med in scope.meds:
        for iid in med.ingredient_ids:
            ing = ctx.kb.ingredients.get(iid)
            is_abx = iid in cats or bool(ing and ing.atc_code and ing.atc_code.startswith(pol.antibiotic_atc_prefixes))
            if not is_abx:
                continue
            name = ingredient_name(ctx.kb, iid)
            if iid not in cats:
                reasons.append(f"{name}: no AWaRe category in the knowledge base")
            else:
                cat, rule = cats[iid]
                if cat in pol.flag_categories:
                    findings.append(
                        make_finding(
                            CheckCode.C13,
                            f"aware_{cat}",
                            pol.category_severity.get(cat, rule.severity),
                            f"Stewardship: {name} ({med.display}) is an AWaRe {cat.replace('_', ' ')} antibiotic",
                            [med],
                            [iid],
                            rule_ref=f"kb:criteria:{rule.id}",
                            source_ref=rule.citation,
                            details={"aware_category": cat},
                        )
                    )
            if med.activity in pol.require_indication_for and not med.indication_codes:
                findings.append(
                    make_finding(
                        CheckCode.C13,
                        "antibiotic_no_indication",
                        pol.no_indication_severity,
                        f"Stewardship: {name} ({med.display}) ordered without a linked indication",
                        [med],
                        [iid],
                        rule_ref="policy:aware.require_indication_for",
                        source_ref=pol.source_ref,
                    )
                )
    return result(CheckCode.C13, findings, reasons)


# ------------------------------------------------------------------ C14


def evaluate_polypharmacy(ctx: CheckContext) -> CheckResult:
    """Count of current medicines (drafts included; unmapped ones count too). Contextual only (INFO)."""
    pol = ctx.policy.polypharmacy
    labels = set(ctx.policy.current_activity_labels)
    current = [m for m in ctx.inp.medications if m.activity in labels]
    superseded = {m.replaces for m in current if m.replaces}
    current = [m for m in current if m.entry_id not in superseded]
    n = len(current)
    reasons = (
        [] if ctx.inp.patient.history_available else ["Patient history unavailable: count covers draft orders only."]
    )
    findings: list[Finding] = []
    kind = (
        "hyperpolypharmacy"
        if n >= pol.hyperpolypharmacy_count.value
        else "polypharmacy"
        if n >= pol.polypharmacy_count.value
        else None
    )
    if kind:
        findings.append(
            make_finding(
                CheckCode.C14,
                kind,
                pol.severity,
                f"{kind.capitalize()}: {n} current medicines",
                current,
                sorted({i for m in current for i in m.ingredient_ids}),
                rule_ref=f"policy:polypharmacy.{kind}_count",
                source_ref=pol.source_ref,
                details={"count": n},
            )
        )
    return result(CheckCode.C14, findings, reasons, notes=[f"{n} current medicine(s)."])
