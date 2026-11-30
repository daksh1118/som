"""C07 Dose-range check.

For each ingredient of each current medicine:

* amount per administration, in base units:
    * dose in presentation units (``{tablet}``, ``1``) × strength per unit;
    * dose volume (``mL``) × concentration strength (``g/L``);
    * dose mass (``mg``) directly, single-ingredient medicines only;
* administrations per day = frequency ÷ period in days. PRN orders use
  ``max_administrations_per_day`` if given, otherwise the timing as the upper bound;
* compare with the KB limit for (ingredient, route, age group): ``max_single`` per
  administration and ``max_daily`` per day.

Cumulative: same ingredient + route across two or more medicines (e.g. paracetamol in an
analgesic and in a cold FDC) is summed and compared with ``max_daily``. If a contributor's
daily amount can't be computed, the total is a lower bound. A lower bound that already
exceeds the limit is still reported. One that doesn't is reported as PARTIAL.

The check never suggests a dose. It only reports that a KB limit is exceeded.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from knowledge_base.domain import AgeGroup, DoseLimit, Route
from services.normalizer.models import Component
from services.normalizer.units import (
    Dimension,
    Quantity,
    UnsupportedUnitError,
    convert,
    days_exact,
    dimension_of,
    is_count_unit,
    to_base,
)
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C07


class _NotComputableError(Exception):
    """A dose quantity can't be derived; the message is a clinician-facing reason."""


@dataclass(frozen=True, slots=True)
class _Contribution:
    med: MedicationEntry
    daily: Quantity | None  # base units; None if not computable


def age_group(age: Decimal | None, adult_from: Decimal, older_from: Decimal) -> AgeGroup | None:
    """Map age (years) to the KB dose-limit age group (None if age unknown)."""
    if age is None:
        return None
    if age < adult_from:
        return AgeGroup.PAEDIATRIC
    if age >= older_from:
        return AgeGroup.OLDER_ADULT
    return AgeGroup.ADULT


def per_administration(med: MedicationEntry, comp: Component) -> Quantity:
    """Amount of ``comp``'s ingredient per administration, in base units.

    Raises:
        _NotComputableError: with the reason.
    """
    dose = med.dosage.dose
    if dose is None:
        raise _NotComputableError("no dose quantity")
    try:
        if is_count_unit(dose.unit):
            if comp.strength is None or dimension_of(comp.strength.unit)[1] is not None:
                raise _NotComputableError("strength per unit unknown")
            return Quantity(value=dose.value * comp.strength.value, unit=comp.strength.unit)
        n_dim, d_dim = dimension_of(dose.unit)
        if d_dim is None and n_dim is Dimension.VOLUME:
            if comp.strength is None or dimension_of(comp.strength.unit)[1] is not Dimension.VOLUME:
                raise _NotComputableError("dose is a volume but strength is not a concentration")
            litres = to_base(dose).value
            return Quantity(value=litres * comp.strength.value, unit=comp.strength.unit.split("/")[0])
        if d_dim is None and n_dim in (Dimension.MASS, Dimension.AMOUNT, Dimension.ACTIVITY, Dimension.EQUIVALENTS):
            if len(med.components) > 1:
                raise _NotComputableError("mass dose given for a combination product")
            return to_base(dose)
    except UnsupportedUnitError as exc:
        raise _NotComputableError(f"unsupported unit '{exc.extensions.get('unit')}'") from exc
    raise _NotComputableError(f"dose unit '{dose.unit}' cannot be related to strength")


def administrations_per_day(med: MedicationEntry) -> Decimal | None:
    """Administrations per day, or None if not determinable."""
    d = med.dosage
    if d.as_needed and d.max_administrations_per_day is not None:
        return d.max_administrations_per_day
    if d.timing is None:
        return None
    per_day = Fraction(d.timing.frequency) / days_exact(Quantity(value=d.timing.period, unit=d.timing.period_unit))
    return Decimal(per_day.numerator) / Decimal(per_day.denominator)


def _fmt(q: Quantity, unit: str) -> str:
    v = convert(q, unit).value
    return f"{v.quantize(Decimal('0.01')).normalize():f} {unit}"


def evaluate(ctx: CheckContext) -> CheckResult:  # noqa: PLR0912, PLR0915
    """Compare per-dose, per-day and cumulative daily amounts with KB dose limits."""
    scope = med_scope(ctx)
    pol = ctx.policy.dose
    bands = ctx.policy.age_bands
    group = age_group(ctx.inp.patient.age_years, bands.adult_from.value, bands.older_adult_from.value)
    reasons = list(scope.reasons)
    findings: list[Finding] = []
    contributions: defaultdict[tuple[str, Route], list[_Contribution]] = defaultdict(list)
    limits: dict[tuple[str, Route], DoseLimit] = {}

    for med in scope.meds:
        try:
            route = Route(med.route)
        except ValueError:
            reasons.append(f"{med.entry_id}: route '{med.route}' not recognised; dose limits not checked")
            continue
        for comp in med.components:
            iid = comp.ingredient_id
            if group is None and ctx.kb.dose_limit_age_groups.get(iid, frozenset()) - {AgeGroup.ANY}:
                reasons.append(
                    f"{med.entry_id}: age unknown; age-specific limits for {ingredient_name(ctx.kb, iid)} not applied"
                )
            limit = ctx.kb.dose_limit(iid, route, group or AgeGroup.ANY)
            if limit is None:
                if iid in ctx.kb.dose_limit_age_groups and group is not None:
                    reasons.append(
                        f"{med.entry_id}: KB has dose limits for {ingredient_name(ctx.kb, iid)} "
                        f"but none for route '{route.value}' / age group '{group.value}'"
                    )
                continue
            limits[(iid, route)] = limit
            try:
                amount = per_administration(med, comp)
            except _NotComputableError as exc:
                reasons.append(f"{med.entry_id}: {ingredient_name(ctx.kb, iid)} dose not computed ({exc})")
                contributions[(iid, route)].append(_Contribution(med, None))
                continue
            base_unit = to_base(Quantity(value=Decimal(1), unit=limit.unit_ucum)).unit
            if amount.unit != base_unit:
                reasons.append(
                    f"{med.entry_id}: dose unit not comparable with KB limit for {ingredient_name(ctx.kb, iid)}"
                )
                contributions[(iid, route)].append(_Contribution(med, None))
                continue
            name = ingredient_name(ctx.kb, iid)
            common = {
                "limit_route": limit.route.value,
                "limit_age_group": limit.age_group.value,
                "limit_unit": limit.unit_ucum,
            }
            if limit.max_single is not None:
                max_single = to_base(Quantity(value=limit.max_single, unit=limit.unit_ucum))
                if amount.value > max_single.value:
                    findings.append(
                        make_finding(
                            CODE,
                            "dose_single",
                            pol.single_dose_severity,
                            f"Dose: {name} {_fmt(amount, limit.unit_ucum)} per dose in {med.display} exceeds KB "
                            f"maximum {_fmt(max_single, limit.unit_ucum)}",
                            [med],
                            [iid],
                            rule_ref=f"kb:dose_limit:{iid}:{limit.route.value}:{limit.age_group.value}",
                            source_ref=limit.source_ref,
                            details={
                                **common,
                                "per_dose": _fmt(amount, limit.unit_ucum),
                                "max_single": _fmt(max_single, limit.unit_ucum),
                            },
                        )
                    )
            per_day = administrations_per_day(med)
            if per_day is None:
                if limit.max_daily is not None:
                    reasons.append(f"{med.entry_id}: frequency unknown; daily total for {name} not computed")
                contributions[(iid, route)].append(_Contribution(med, None))
                continue
            daily = Quantity(value=amount.value * per_day, unit=amount.unit)
            contributions[(iid, route)].append(_Contribution(med, daily))
            if limit.max_daily is not None:
                max_daily = to_base(Quantity(value=limit.max_daily, unit=limit.unit_ucum))
                if daily.value > max_daily.value:
                    findings.append(
                        make_finding(
                            CODE,
                            "dose_daily",
                            pol.daily_dose_severity,
                            f"Dose: {name} {_fmt(daily, limit.unit_ucum)}/day in {med.display} exceeds KB "
                            f"maximum {_fmt(max_daily, limit.unit_ucum)}/day",
                            [med],
                            [iid],
                            rule_ref=f"kb:dose_limit:{iid}:{limit.route.value}:{limit.age_group.value}",
                            source_ref=limit.source_ref,
                            details={
                                **common,
                                "per_day": _fmt(daily, limit.unit_ucum),
                                "max_daily": _fmt(max_daily, limit.unit_ucum),
                            },
                        )
                    )

    for (iid, route), contribs in sorted(contributions.items()):
        meds = {c.med.entry_id for c in contribs}
        limit = limits[(iid, route)]
        if len(meds) < 2 or limit.max_daily is None:
            continue
        known = [c.daily for c in contribs if c.daily is not None]
        if not known:
            continue
        total = Quantity(value=sum((q.value for q in known), Decimal(0)), unit=known[0].unit)
        max_daily = to_base(Quantity(value=limit.max_daily, unit=limit.unit_ucum))
        incomplete = len(known) < len(contribs)
        name = ingredient_name(ctx.kb, iid)
        if total.value > max_daily.value:
            findings.append(
                make_finding(
                    CODE,
                    "dose_cumulative",
                    pol.cumulative_daily_severity,
                    f"Cumulative {name} {'≥ ' if incomplete else ''}{_fmt(total, limit.unit_ucum)}/day across "
                    f"{len(meds)} medicines exceeds KB maximum {_fmt(max_daily, limit.unit_ucum)}/day",
                    [c.med for c in contribs],
                    [iid],
                    rule_ref=f"kb:dose_limit:{iid}:{limit.route.value}:{limit.age_group.value}:cumulative",
                    source_ref=limit.source_ref,
                    details={
                        "total_per_day": _fmt(total, limit.unit_ucum),
                        "lower_bound": incomplete,
                        "max_daily": _fmt(max_daily, limit.unit_ucum),
                        "contributions": {
                            c.med.entry_id: (_fmt(c.daily, limit.unit_ucum) if c.daily else None) for c in contribs
                        },
                    },
                )
            )
        elif incomplete:
            reasons.append(f"Cumulative daily {name} incomplete: some contributing doses could not be computed")
    return result(CODE, findings, sorted(set(reasons), key=reasons.index))
