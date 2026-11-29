from __future__ import annotations

import datetime as dt
from decimal import Decimal as D

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from knowledge_base.domain import Severity
from services.normalizer.units import Quantity
from services.rule_engine.inputs import ActivityLabel, EngineInput, Observation, PatientContext, Sex
from services.rule_engine.policy import load_policy
from services.rule_engine.prioritise import Tier, _escalate, prioritise, suppression_key
from services.rule_engine.results import CheckCode, CheckStatus, EngineResult, Finding, FindingMedicine

POLICY = load_policy().policy
AS_OF = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
D_, C_, L_, U_ = ActivityLabel.DRAFT, ActivityLabel.CONFIRMED_ACTIVE, ActivityLabel.LIKELY_ACTIVE, ActivityLabel.UNKNOWN


def finding(fid: str, sev: Severity, labels: tuple[ActivityLabel, ...], *, code: CheckCode = CheckCode.C02,
            kind: str = "ddi", ings: tuple[str, ...] = ("a", "b"), entries: tuple[str, ...] | None = None) -> Finding:
    entries = entries or tuple(f"e{i}" for i in range(len(labels)))
    return Finding(id=fid, check_code=code, kind=kind, severity=sev, summary="s",
                   medicines=tuple(FindingMedicine(entry_id=e, display=e, activity=lab) for e, lab in zip(entries, labels, strict=True)),
                   ingredient_ids=ings, rule_ref=f"r:{fid}", source_ref="SYNTHETIC")


def result(*findings: Finding) -> EngineResult:
    from services.rule_engine.results import CheckResult  # noqa: PLC0415

    return EngineResult(engine_version="t", policy_version="t", policy_checksum="t", kb_release_id="k", kb_version="k",
                        kb_checksum="k", kb_synthetic=True, input_hash="h",
                        checks=(CheckResult(code=CheckCode.C02, name="x", status=CheckStatus.PERFORMED, findings=findings),))


def inp(age: int | None = 50, scr: str | None = None, sex: Sex = Sex.MALE) -> EngineInput:
    obs = () if scr is None else (Observation(code="2160-0", value=Quantity(value=D(scr), unit="mg/dL"),
                                              effective=AS_OF - dt.timedelta(days=1)),)
    return EngineInput(as_of=AS_OF, medications=(), patient=PatientContext(
        age_years=D(age) if age is not None else None, sex=sex, observations=obs))


@pytest.mark.parametrize(("sev", "labels", "tier"), [
    (Severity.CONTRAINDICATED, (D_, C_), Tier.INTERRUPTIVE),
    (Severity.CONTRAINDICATED, (C_, C_), Tier.INTERRUPTIVE),          # existing contraindicated still interrupts
    (Severity.CONTRAINDICATED, (L_, U_), Tier.INTERRUPTIVE),
    (Severity.MAJOR, (D_, C_), Tier.INTERRUPTIVE),
    (Severity.MAJOR, (D_, D_), Tier.INTERRUPTIVE),
    (Severity.MAJOR, (D_, L_), Tier.PASSIVE),                         # likely-active partner → passive
    (Severity.MAJOR, (D_, U_), Tier.PASSIVE),
    (Severity.MAJOR, (C_, C_), Tier.PASSIVE),                         # no draft involved
    (Severity.MODERATE, (D_, C_), Tier.PASSIVE),
    (Severity.MINOR, (D_, C_), Tier.INFO),
])
def test_tier_rules(sev: Severity, labels: tuple[ActivityLabel, ...], tier: Tier) -> None:
    (a,) = prioritise(result(finding("f", sev, labels)), inp(), POLICY)
    assert a.tier is tier
    assert a.final_severity is sev


def test_policy_switches() -> None:
    no_existing = POLICY.model_copy(update={"prioritisation": POLICY.prioritisation.model_copy(
        update={"interrupt_existing_contraindicated": False})})
    (a,) = prioritise(result(finding("f", Severity.CONTRAINDICATED, (C_, C_))), inp(), no_existing)
    assert a.tier is Tier.PASSIVE
    anywhere = POLICY.model_copy(update={"prioritisation": POLICY.prioritisation.model_copy(
        update={"interruptive_requires_draft": False})})
    (b,) = prioritise(result(finding("f", Severity.MAJOR, (C_, C_))), inp(), anywhere)
    assert b.tier is Tier.INTERRUPTIVE


def test_age_modifier_escalates_and_is_capped() -> None:
    res = result(finding("m", Severity.MODERATE, (D_, C_)), finding("j", Severity.MAJOR, (D_, L_), ings=("c", "d")),
                 finding("x", Severity.CONTRAINDICATED, (D_, C_), ings=("e", "f")),
                 finding("o", Severity.MODERATE, (D_, C_), code=CheckCode.C01, kind="duplicate_class", ings=("g", "h")))
    alerts = {a.finding_id: a for a in prioritise(res, inp(age=85), POLICY)}
    assert alerts["m"].final_severity is Severity.MAJOR and alerts["m"].modifiers == ("very-old-age",)
    assert alerts["m"].tier is Tier.INTERRUPTIVE
    assert alerts["j"].final_severity is Severity.MAJOR                # capped: never auto-contraindicated
    assert alerts["x"].final_severity is Severity.CONTRAINDICATED
    assert alerts["o"].final_severity is Severity.MODERATE and alerts["o"].modifiers == ()  # C01 not targeted


def test_egfr_modifier_uses_c05_creatinine_selection() -> None:
    res = result(finding("m", Severity.MINOR, (D_, C_)))
    (low,) = prioritise(res, inp(age=70, scr="2.4"), POLICY)       # eGFR 28.3
    assert low.final_severity is Severity.MODERATE and low.modifiers == ("severe-renal-impairment",)
    (normal,) = prioritise(res, inp(age=70, scr="1.0"), POLICY)
    assert normal.final_severity is Severity.MINOR
    (unknown,) = prioritise(res, inp(age=None, scr="2.4"), POLICY)
    assert unknown.modifiers == ()
    (both,) = prioritise(res, inp(age=85, scr="2.4"), POLICY)
    assert both.final_severity is Severity.MAJOR and len(both.modifiers) == 2


def test_escalate_helper() -> None:
    assert _escalate(Severity.MINOR, 1, Severity.MAJOR) is Severity.MODERATE
    assert _escalate(Severity.MAJOR, 1, Severity.MAJOR) is Severity.MAJOR
    assert _escalate(Severity.CONTRAINDICATED, 1, Severity.MAJOR) is Severity.CONTRAINDICATED


def test_suppression_by_problem_not_by_entry_ids() -> None:
    a = finding("f1", Severity.MAJOR, (D_, C_), entries=("draft:d1", "MedicationRequest/1"))
    b = finding("f2", Severity.MAJOR, (D_, C_), entries=("draft:zz", "MedicationRequest/1"))
    b = b.model_copy(update={"rule_ref": a.rule_ref})
    assert suppression_key(a) == suppression_key(b)
    (alert,) = prioritise(result(b), inp(), POLICY, overridden_keys={suppression_key(a)})
    assert alert.tier is Tier.SUPPRESSED


def test_groups_overlapping_findings_one_primary() -> None:
    entries = ("draft:d1", "MedicationRequest/1")
    ddi = finding("ddi", Severity.MODERATE, (D_, C_), entries=entries)
    dup = finding("dup", Severity.MAJOR, (D_, C_), code=CheckCode.C01, kind="duplicate_class", entries=entries)
    other = finding("o", Severity.MINOR, (D_, C_), ings=("x", "y"), entries=entries)
    alerts = {a.finding_id: a for a in prioritise(result(ddi, dup, other), inp(), POLICY)}
    assert alerts["ddi"].group_id == alerts["dup"].group_id != alerts["o"].group_id
    assert alerts["dup"].primary and not alerts["ddi"].primary
    assert alerts["dup"].related_finding_ids == ("ddi",)
    assert alerts["o"].primary


sev_st = st.sampled_from(list(Severity))
lab_st = st.sampled_from([D_, C_, L_, U_])


@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(sev_st, lab_st, lab_st), min_size=1, max_size=8), st.integers(18, 100), st.randoms())
def test_prioritise_order_independent_and_never_lowers_severity(specs: list[tuple[Severity, ActivityLabel, ActivityLabel]],
                                                                age: int, rnd: object) -> None:
    fs = [finding(f"f{i}", s, (a, b), ings=(f"i{i}", f"j{i}")) for i, (s, a, b) in enumerate(specs)]
    shuffled = list(fs)
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]
    a1 = {a.finding_id: a for a in prioritise(result(*fs), inp(age=age), POLICY)}
    a2 = {a.finding_id: a for a in prioritise(result(*shuffled), inp(age=age), POLICY)}
    assert a1 == a2
    for f in fs:
        assert a1[f.id].final_severity.rank <= f.severity.rank
        if f.severity is not Severity.CONTRAINDICATED:
            assert a1[f.id].final_severity is not Severity.CONTRAINDICATED
