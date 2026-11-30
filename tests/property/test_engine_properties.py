"""Property-based tests for the normaliser and rule engine (Hypothesis)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal as D

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from knowledge_base.memory import InMemoryKB
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity, convert, to_base
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    PatientContext,
    Sex,
    Timing,
)
from services.rule_engine.policy import load_policy
from services.rule_engine.renal_function import ckd_epi_2021, cockcroft_gault
from services.rule_engine.results import CheckCode, CheckStatus

POLICY = load_policy()
AS_OF = dt.datetime(2026, 11, 28, 9, tzinfo=dt.UTC)
PROFILE = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])

scr = st.decimals(min_value=D("0.2"), max_value=D("15"), places=2)
age = st.integers(min_value=18, max_value=110).map(D)
weight = st.integers(min_value=30, max_value=200).map(D)
sex = st.sampled_from([Sex.MALE, Sex.FEMALE])


# ---------------------------------------------------------------- renal monotonicity

@PROFILE
@given(scr, scr, age, sex)
def test_egfr_non_increasing_in_creatinine(a: D, b: D, years: D, s: Sex) -> None:
    lo, hi = sorted((a, b))
    assert ckd_epi_2021(hi, years, s) <= ckd_epi_2021(lo, years, s)


@PROFILE
@given(scr, age, age, sex)
def test_egfr_non_increasing_in_age(c: D, a1: D, a2: D, s: Sex) -> None:
    young, old = sorted((a1, a2))
    assert ckd_epi_2021(c, old, s) <= ckd_epi_2021(c, young, s)


@PROFILE
@given(scr, scr, age, weight, weight, sex)
def test_crcl_monotone(c1: D, c2: D, years: D, w1: D, w2: D, s: Sex) -> None:
    lo_c, hi_c = sorted((c1, c2))
    lo_w, hi_w = sorted((w1, w2))
    assert cockcroft_gault(years, lo_w, hi_c, s) <= cockcroft_gault(years, lo_w, lo_c, s)
    assert cockcroft_gault(years, lo_w, lo_c, s) <= cockcroft_gault(years, hi_w, lo_c, s)


@PROFILE
@given(scr, age)
def test_female_crcl_lower_than_male(c: D, years: D) -> None:
    assert cockcroft_gault(years, D(70), c, Sex.FEMALE) <= cockcroft_gault(years, D(70), c, Sex.MALE)


# ---------------------------------------------------------------- unit round trips

mass_units = st.sampled_from(["g", "mg", "ug", "ng", "kg"])
volume_units = st.sampled_from(["L", "dL", "mL"])
values = st.decimals(min_value=D("0.000001"), max_value=D("1000000"), places=6)


@PROFILE
@given(values, mass_units, mass_units)
def test_mass_round_trip_exact(v: D, u1: str, u2: str) -> None:
    q = Quantity(value=v, unit=u1)
    assert convert(convert(q, u2), u1).value == v


@PROFILE
@given(values, mass_units, volume_units, st.sampled_from(["mg/mL", "g/L", "ug/mL", "mg/5.mL", "mg/dL"]))
def test_concentration_base_round_trip(v: D, _m: str, _v: str, unit: str) -> None:
    q = Quantity(value=v, unit=unit)
    assert convert(to_base(q), unit).value == v


# ---------------------------------------------------------------- engine-level properties

PRODUCTS = ["Synthamol 500", "Synthocold", "Synbrufen 400", "Synaprox 250", "Synprazole 20", "Synpanto 40",
            "Synfarin 5", "Synaspirin 75", "Synamox 500", "Syncefalex 500", "Synclar 500", "Synformin 500",
            "Synmet-G1", "Synpril 10", "Synlactone 25", "Synvastin 20", "Synthamol Suspension"]


def entries(kb: InMemoryKB, names: list[str], doses: list[int] | None = None) -> list[MedicationEntry]:
    norm = Normaliser(kb)
    out = []
    for i, name in enumerate(names):
        r = norm.resolve(name)
        out.append(MedicationEntry(
            entry_id=f"m{i:02d}", display=name, activity=ActivityLabel.DRAFT, resolution=r.status,
            product_id=r.product_id, components=r.components,
            dosage=DoseInstruction(dose=Quantity(value=D(doses[i] if doses else 1), unit="{tablet}"),
                                   timing=Timing(frequency=1, period=D(1)))))
    return out


def run(kb: InMemoryKB, meds: list[MedicationEntry], **patient: object) -> object:
    return evaluate(EngineInput(as_of=AS_OF, medications=tuple(meds),
                                patient=PatientContext(**patient)), kb, POLICY)  # type: ignore[arg-type]


@PROFILE
@given(st.lists(st.sampled_from(PRODUCTS), min_size=2, max_size=8, unique=True), st.randoms(use_true_random=False))
def test_ddi_symmetric_under_permutation(kb: InMemoryKB, names: list[str], rnd: object) -> None:
    meds = entries(kb, names)
    shuffled = list(meds)
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]
    a = run(kb, meds).check(CheckCode.C02)  # type: ignore[attr-defined]
    b = run(kb, shuffled).check(CheckCode.C02)  # type: ignore[attr-defined]
    assert {f.id for f in a.findings} == {f.id for f in b.findings}
    # every finding pair is a KB pair, in either order
    for f in a.findings:
        x, y = f.ingredient_ids
        assert kb.interactions(x, y) == kb.interactions(y, x) != ()


@PROFILE
@given(st.integers(1, 4), st.integers(1, 6), st.integers(1, 4), st.integers(1, 6))
def test_cumulative_paracetamol_is_additive(kb: InMemoryKB, t1: int, f1: int, t2: int, f2: int) -> None:
    norm = Normaliser(kb)

    def make(i: str, name: str, tabs: int, freq: int) -> MedicationEntry:
        r = norm.resolve(name)
        return MedicationEntry(entry_id=i, display=name, activity=ActivityLabel.DRAFT, resolution=r.status,
                               components=r.components, product_id=r.product_id,
                               dosage=DoseInstruction(dose=Quantity(value=D(tabs), unit="{tablet}"),
                                                      timing=Timing(frequency=freq, period=D(1))))

    meds = [make("m1", "Synthamol 500", t1, f1), make("m2", "Synthocold", t2, f2)]
    total_mg = 500 * t1 * f1 + 325 * t2 * f2
    c07 = run(kb, meds, age_years=D(40)).check(CheckCode.C07)  # type: ignore[attr-defined]
    cumulative = [f for f in c07.findings if f.kind == "dose_cumulative"]
    assert bool(cumulative) == (total_mg > 4000)
    if cumulative:
        assert cumulative[0].details["total_per_day"] == f"{total_mg} mg"


@PROFILE
@given(st.lists(st.sampled_from([*PRODUCTS, "Qwertyx", "synthamol"]), min_size=1, max_size=6),
       st.sampled_from(["available", "no_known", "unavailable"]), st.booleans(),
       st.one_of(st.none(), st.integers(0, 100).map(D)))
def test_never_silent_when_incomplete(kb: InMemoryKB, names: list[str], allergy: str, history: bool,
                                      years: D | None) -> None:
    res = run(kb, entries(kb, names), allergy_history=allergy, history_available=history, age_years=years)
    for c in res.checks:  # type: ignore[attr-defined]
        if c.status is not CheckStatus.PERFORMED:
            assert c.reasons, c.code
    # Invariant: "no problems" may only be stated when every check was fully performed.
    assert not res.may_state_no_problems or res.complete  # type: ignore[attr-defined]
