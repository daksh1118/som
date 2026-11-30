"""C05 Renal dose check.

1. Select the most recent usable serum creatinine (LOINC per policy, accepted status,
   not in the future, within the look-back window). Ties go to the higher value (conservative).
2. Compute CKD-EPI 2021 eGFR (needs age, sex) and Cockcroft–Gault CrCl (also needs a
   recent weight). Both are adult formulas; under the policy's adult age neither is computed.
3. For every KB renal rule of every current ingredient, use the metric the rule names,
   and match ``min ≤ value < max``.

No current ingredient has a renal rule → PERFORMED (nothing applies).
Rules exist but no metric could be computed → NOT_PERFORMED with reasons.
Some rules couldn't be evaluated → PARTIAL.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from knowledge_base.domain import RenalMetric, RenalRule
from services.normalizer.units import UnsupportedUnitError, convert, creatinine_mg_dl
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.inputs import EngineInput, MedicationEntry, Observation
from services.rule_engine.policy import CheckPolicy, threshold_days
from services.rule_engine.renal_function import RenalInputError, ckd_epi_2021, cockcroft_gault
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C05
UNITS = {RenalMetric.EGFR: "mL/min/{1.73_m2}", RenalMetric.CRCL: "mL/min"}
FORMULA = {RenalMetric.EGFR: "CKD-EPI 2021", RenalMetric.CRCL: "Cockcroft-Gault"}


@dataclass(frozen=True, slots=True)
class _Lab:
    value: Decimal
    effective: dt.datetime


def _latest(
    ctx: CheckContext, codes: tuple[str, ...], max_age_days: Decimal, *, kind: str
) -> tuple[_Lab | None, list[str]]:
    """Most recent usable observation converted by ``kind`` ('creatinine' mg/dL or 'weight' kg)."""
    return _latest_obs(ctx.inp, ctx.policy, codes, max_age_days, kind=kind)


def _latest_obs(
    inp: EngineInput, policy: CheckPolicy, codes: tuple[str, ...], max_age_days: Decimal, *, kind: str
) -> tuple[_Lab | None, list[str]]:
    pol = policy.renal
    as_of = inp.as_of
    window = dt.timedelta(days=float(max_age_days))
    reasons: list[str] = []
    usable: list[_Lab] = []
    candidates = [o for o in inp.patient.observations if o.code in codes]
    for o in candidates:
        if o.status not in pol.accepted_observation_status or o.effective > as_of:
            continue
        if as_of - o.effective > window:
            continue
        value = _convert(o, kind)
        if value is None:
            reasons.append(f"{kind} result in unsupported unit '{o.value.unit}' ignored")
            continue
        usable.append(_Lab(value, o.effective))
    if not usable:
        state = "stale" if candidates else "missing"
        reasons.append(f"No usable {kind} within {max_age_days} days ({state}).")
        return None, reasons
    return max(usable, key=lambda lab: (lab.effective, lab.value)), reasons


def current_egfr(inp: EngineInput, policy: CheckPolicy) -> Decimal | None:
    """CKD-EPI 2021 eGFR from the same creatinine selection C05 uses (None if not computable)."""
    p = inp.patient
    if not p.labs_available or p.age_years is None or p.age_years < policy.age_bands.adult_from.value:
        return None
    creat, _ = _latest_obs(
        inp, policy, policy.renal.creatinine_loinc, threshold_days(policy.renal.creatinine_max_age), kind="creatinine"
    )
    if creat is None:
        return None
    try:
        return ckd_epi_2021(creat.value, p.age_years, p.sex)
    except RenalInputError:
        return None


def _convert(o: Observation, kind: str) -> Decimal | None:
    try:
        if kind == "creatinine":
            return creatinine_mg_dl(o.value)
        return convert(o.value, "kg").value
    except UnsupportedUnitError:
        return None


def _in_range(rule: RenalRule, value: Decimal) -> bool:
    return (rule.min is None or value >= rule.min) and (rule.max is None or value < rule.max)


def evaluate(ctx: CheckContext) -> CheckResult:  # noqa: PLR0912
    """Compare current renally-handled medicines with the patient's estimated renal function."""
    scope = med_scope(ctx)
    pol = ctx.policy.renal
    targets: list[tuple[MedicationEntry, str, RenalRule]] = [
        (m, iid, rule)
        for m in scope.meds
        for iid in m.ingredient_ids
        for rule in ctx.kb.renal_rules_by_ingredient.get(iid, ())
    ]
    if not targets:
        return result(CODE, [], scope.reasons)

    reasons = list(scope.reasons)
    patient = ctx.inp.patient
    if not patient.labs_available:
        return result(
            CODE, [], [*reasons, "Laboratory results unavailable: renal function not assessed."], not_performed=True
        )
    metrics: dict[RenalMetric, Decimal] = {}
    creat, r = _latest(ctx, pol.creatinine_loinc, threshold_days(pol.creatinine_max_age), kind="creatinine")
    reasons += r
    age = patient.age_years
    adult = ctx.policy.age_bands.adult_from.value
    if age is None:
        reasons.append("Age unknown: renal function cannot be estimated.")
    elif age < adult:
        reasons.append(f"Age below {adult}: adult renal formulas not applicable.")
    needed = {rule.metric for _, _, rule in targets}
    weight: _Lab | None = None
    if creat is not None and age is not None and age >= adult:
        if RenalMetric.EGFR in needed:
            try:
                metrics[RenalMetric.EGFR] = ckd_epi_2021(creat.value, age, patient.sex)
            except RenalInputError as exc:
                reasons.append(f"eGFR not computed: {exc}.")
        if RenalMetric.CRCL in needed:
            weight, r = _latest(ctx, pol.weight_loinc, threshold_days(pol.weight_max_age), kind="weight")
            reasons += r
            if weight is not None:
                try:
                    metrics[RenalMetric.CRCL] = cockcroft_gault(age, weight.value, creat.value, patient.sex)
                except RenalInputError as exc:
                    reasons.append(f"CrCl not computed: {exc}.")

    findings: list[Finding] = []
    skipped = 0
    for med, iid, rule in targets:
        value = metrics.get(rule.metric)
        if value is None:
            skipped += 1
            continue
        if not _in_range(rule, value):
            continue
        bounds = ("" if rule.min is None else f"≥{rule.min.normalize():f}") + (
            "" if rule.max is None else ("–" if rule.min is not None else "<") + f"{rule.max.normalize():f}"
        )
        findings.append(
            make_finding(
                CODE,
                f"renal_{rule.action.value}",
                pol.action_severity[rule.action],
                f"Renal: {ingredient_name(ctx.kb, iid)} ({med.display}) with {rule.metric.value.upper()} "
                f"{value} — KB advises {rule.action.value} at {bounds}",
                [med],
                [iid],
                rule_ref=f"kb:renal_rule:{iid}:{rule.metric.value}:{rule.min}:{rule.max}",
                source_ref=rule.source_ref,
                details={
                    "metric": rule.metric.value,
                    "value": str(value),
                    "unit": UNITS[rule.metric],
                    "formula": FORMULA[rule.metric],
                    "action": rule.action.value,
                    "note": rule.note,
                    "rule_min": None if rule.min is None else str(rule.min),
                    "rule_max": None if rule.max is None else str(rule.max),
                    "creatinine_mg_dl": str(creat.value.quantize(Decimal("0.01"))) if creat else None,
                    "creatinine_date": creat.effective.isoformat() if creat else None,
                    "weight_kg": str(weight.value) if weight and rule.metric is RenalMetric.CRCL else None,
                },
            )
        )
    if skipped == len(targets):
        return result(CODE, [], reasons or ["Renal function could not be estimated."], not_performed=True)
    if skipped:
        reasons.append(f"{skipped} renal rule(s) not evaluated because the required metric was unavailable.")
    else:
        # Every rule was evaluated: missing-input notes about unneeded metrics are not reasons.
        reasons = list(scope.reasons)
    return result(CODE, findings, reasons)
