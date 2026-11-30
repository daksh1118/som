from __future__ import annotations

import datetime as dt
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from knowledge_base.domain import AgeGroup
from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from services.common.errors import KBIntegrityError
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity
from services.rule_engine import checks as checks_pkg
from services.rule_engine import engine as engine_mod
from services.rule_engine.checks.base import CheckContext, result, summary
from services.rule_engine.checks.c07_dose import age_group
from services.rule_engine.engine import evaluate, input_hash
from services.rule_engine.golden import (
    GoldenCase,
    build_input,
    compare,
    load_suites,
    parse_quantity,
    parse_timing,
)
from services.rule_engine.inputs import (
    ActivityLabel,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    Observation,
    PatientContext,
    Sex,
    Timing,
)
from services.rule_engine.policy import LoadedPolicy, load_policy, threshold_days
from services.rule_engine.results import CheckCode, CheckStatus
from services.rule_engine.version import ENGINE_VERSION

AS_OF = dt.datetime(2026, 11, 28, 9, tzinfo=dt.UTC)
POLICY = load_policy()


def med(norm: Normaliser, entry_id: str, text: str, *, label: ActivityLabel = ActivityLabel.DRAFT,
        dose: str | None = "1 {tablet}", timing: str | None = "1/d", route: str = "oral") -> MedicationEntry:
    r = norm.resolve(text)
    return MedicationEntry(
        entry_id=entry_id, display=text, activity=label, resolution=r.status, product_id=r.product_id,
        components=r.components, route=route,
        dosage=DoseInstruction(dose=parse_quantity(dose) if dose else None,
                               timing=parse_timing(timing) if timing else None))


@pytest.fixture(scope="module")
def norm(kb: InMemoryKB) -> Normaliser:
    return Normaliser(kb)


def run(kb: InMemoryKB, meds: list[MedicationEntry], policy: LoadedPolicy = POLICY, **patient: Any) -> Any:
    return evaluate(EngineInput(as_of=AS_OF, medications=tuple(meds), patient=PatientContext(**patient)), kb, policy)


def with_policy(**changes: Any) -> LoadedPolicy:
    p = POLICY.policy
    for section, values in changes.items():
        p = p.model_copy(update={section: getattr(p, section).model_copy(update=values)})
    return LoadedPolicy(policy=p, checksum="test")


# ------------------------------------------------------------------ engine contract

def test_every_catalogue_check_reported_in_order(kb: InMemoryKB, norm: Normaliser) -> None:
    res = run(kb, [med(norm, "m1", "Synthamol 500")])
    assert [c.code for c in res.checks] == list(CheckCode)
    assert not any("Not implemented" in r for c in res.checks for r in c.reasons)  # all 14 implemented (0.4.0)
    assert res.engine_version == ENGINE_VERSION


def test_never_claims_no_problems_when_any_check_incomplete(kb: InMemoryKB, norm: Normaliser) -> None:
    res = run(kb, [med(norm, "m1", "Synthamol 500")], allergy_history="no_known")  # age unknown → C08 not performed
    assert res.findings == ()
    assert res.check(CheckCode.C08).status is CheckStatus.NOT_PERFORMED
    assert not res.complete
    assert not res.may_state_no_problems


def test_may_state_no_problems_only_with_complete_data(kb: InMemoryKB, norm: Normaliser) -> None:
    """Acceptance criterion 2, positive side: with every input available and nothing wrong, all 14
    checks are PERFORMED and the engine may say "no problems found"."""
    res = run(kb, [med(norm, "m1", "Synthamol 500", dose="1 {tablet}", timing="3/d")], allergy_history="no_known",
              age_years=D(45), sex=Sex.FEMALE, pregnant=False, lactating=False,
              observations=(obs("2160-0", "0.8", "mg/dL"),))
    assert [c.code for c in res.checks if c.status is not CheckStatus.PERFORMED] == []
    assert res.complete and res.findings == () and res.may_state_no_problems


def test_complete_only_when_all_performed(kb: InMemoryKB, norm: Normaliser, monkeypatch: pytest.MonkeyPatch) -> None:
    def ok(ctx: CheckContext, code: CheckCode = CheckCode.C01) -> Any:
        return result(code, [])

    monkeypatch.setattr(engine_mod, "IMPLEMENTED", {c: (lambda ctx, c=c: ok(ctx, c)) for c in CheckCode})
    res = run(kb, [med(norm, "m1", "Synthamol 500")])
    assert res.complete
    assert res.may_state_no_problems


def test_check_exception_is_contained(kb: InMemoryKB, norm: Normaliser, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_: CheckContext) -> Any:
        raise RuntimeError("bug")

    monkeypatch.setitem(checks_pkg.IMPLEMENTED, CheckCode.C02, boom)
    res = run(kb, [med(norm, "m1", "Synfarin 5"), med(norm, "m2", "Synaspirin 75")])
    c02 = res.check(CheckCode.C02)
    assert c02.status is CheckStatus.NOT_PERFORMED
    assert "internal error (RuntimeError)" in c02.reasons[0]
    assert res.check(CheckCode.C01).status is CheckStatus.PERFORMED


def test_reproducibility_stamp_and_determinism(kb: InMemoryKB, norm: Normaliser) -> None:
    meds = [med(norm, "m1", "Synfarin 5"), med(norm, "m2", "Synaspirin 75")]
    a, b = run(kb, meds), run(kb, list(reversed(meds)))
    assert a.kb_checksum == kb.info.checksum and a.kb_synthetic
    assert a.policy_checksum == POLICY.checksum and a.engine_version == ENGINE_VERSION
    assert [f.id for f in a.findings] == [f.id for f in b.findings]
    assert a.input_hash != b.input_hash  # input order is part of the snapshot
    assert input_hash(EngineInput(as_of=AS_OF, medications=tuple(meds), patient=PatientContext())) == a.input_hash


def test_result_helpers() -> None:
    with pytest.raises(ValueError, match="requires a reason"):
        result(CheckCode.C01, [], not_performed=True)
    long = "word " * 60
    assert len(summary(long)) <= 140
    assert summary(long).endswith("…")
    assert summary("short") == "short"


# ------------------------------------------------------------------ policy

def test_policy_checksum_stable_and_sensitive() -> None:
    again = load_policy()
    assert again.checksum == POLICY.checksum
    assert with_policy(dose={"single_dose_severity": "minor"}).policy != POLICY.policy


def test_policy_errors(tmp_path: Path) -> None:
    with pytest.raises(KBIntegrityError, match="not found"):
        load_policy(tmp_path / "missing.yaml")
    bad = tmp_path / "p.yaml"
    bad.write_text("version: x\n", encoding="utf-8")
    with pytest.raises(KBIntegrityError, match="validation"):
        load_policy(bad)
    with pytest.raises(KBIntegrityError):
        threshold_days(POLICY.policy.age_bands.adult_from)


def test_policy_schema_committed() -> None:
    from services.rule_engine.policy import POLICY_SCHEMA_PATH, render_policy_schema  # noqa: PLC0415

    assert POLICY_SCHEMA_PATH.read_text(encoding="utf-8") == render_policy_schema()


# ------------------------------------------------------------------ C01 allow-lists

def test_allowed_atc4_class(kb: InMemoryKB, norm: Normaliser) -> None:
    meds = [med(norm, "m1", "Synprazole 20"), med(norm, "m2", "Synpanto 40")]
    assert run(kb, meds).check(CheckCode.C01).findings
    pol = with_policy(duplication={"allowed_atc4_classes": ("A02BC",)})
    assert run(kb, meds, pol).check(CheckCode.C01).findings == ()


def test_allowed_ingredient_pair(kb: InMemoryKB, norm: Normaliser) -> None:
    meds = [med(norm, "m1", "Synbrufen 400"), med(norm, "m2", "Synaprox 250")]
    pol = with_policy(duplication={"allowed_ingredient_pairs": (("ing.naproxen", "ing.ibuprofen"),)})
    assert run(kb, meds, pol).check(CheckCode.C01).findings == ()


# ------------------------------------------------------------------ C02 intra-product

def test_intra_product_pairs_opt_in(bundle_copy: Path) -> None:
    with (bundle_copy / "interactions.yaml").open("a", encoding="utf-8") as fh:
        fh.write('- {id: ddi.syn.9, ingredient_a: ing.metformin, ingredient_b: ing.glimepiride, severity: minor,'
                 ' evidence_level: theoretical, mechanism: "SYNTHETIC m", management: "SYNTHETIC g",'
                 ' source_ref: "SYNTHETIC-x"}\n')
    kb2 = InMemoryKB.from_bundle(load_bundle_from_directory(bundle_copy), "x")
    meds = [med(Normaliser(kb2), "m1", "Synmet-G1")]
    assert run(kb2, meds).check(CheckCode.C02).findings == ()
    (f,) = run(kb2, meds, with_policy(interaction={"include_intra_product_pairs": True})).check(CheckCode.C02).findings
    assert f.details["intra_product"] is True
    assert [m.entry_id for m in f.medicines] == ["m1"]


# ------------------------------------------------------------------ C05 edge branches

def obs(code: str, value: str, unit: str, days: int = 1) -> Observation:
    return Observation(code=code, value=Quantity(value=D(value), unit=unit), effective=AS_OF - dt.timedelta(days=days))


def test_renal_unsupported_units(kb: InMemoryKB, norm: Normaliser) -> None:
    res = run(kb, [med(norm, "m1", "Synclar 500")], age_years=D(70), sex=Sex.MALE,
              observations=(obs("2160-0", "2.4", "mg"), obs("2160-0", "2.4", "mg/dL", 2),
                            obs("29463-7", "130", "[lb_av]")))
    c05 = res.check(CheckCode.C05)
    assert c05.status is CheckStatus.NOT_PERFORMED
    assert any("unsupported unit 'mg'" in r for r in c05.reasons)
    assert any("weight result in unsupported unit" in r for r in c05.reasons)


def test_renal_weight_nonsense_value(kb: InMemoryKB, norm: Normaliser) -> None:
    res = run(kb, [med(norm, "m1", "Synclar 500")], age_years=D(70), sex=Sex.MALE,
              observations=(obs("2160-0", "2.4", "mg/dL"), obs("29463-7", "0", "kg")))
    assert any("CrCl not computed" in r for r in res.check(CheckCode.C05).reasons)


def test_renal_finding_details(kb: InMemoryKB, norm: Normaliser) -> None:
    res = run(kb, [med(norm, "m1", "Synformin 500")], age_years=D(70), sex=Sex.MALE,
              observations=(obs("2160-0", "1.8", "mg/dL"),))
    (f,) = res.check(CheckCode.C05).findings
    assert f.details["value"] == "40.0"
    assert f.details["formula"] == "CKD-EPI 2021"
    assert f.details["rule_min"] == "30" and f.details["rule_max"] == "45"
    assert f.source_ref == "SYNTHETIC-FIXTURE#renal-0002"


# ------------------------------------------------------------------ C07 edge branches

@pytest.mark.parametrize(("text", "dose", "route", "reason"), [
    ("Synthamol 500", "1 {tablet}", "by-mouth", "route 'by-mouth' not recognised"),
    ("Synthamol Suspension", "1 {tablet}", "oral", "strength per unit unknown"),
    ("Synthamol 500", "5 mL", "oral", "dose is a volume but strength is not a concentration"),
    ("Synthamol 500", "1 tsp", "oral", "unsupported unit 'tsp'"),
    ("Synthamol 500", "1 %", "oral", "cannot be related to strength"),
    ("Synthamol 500", "100 [iU]", "oral", "dose unit not comparable"),
])
def test_dose_not_computable(kb: InMemoryKB, norm: Normaliser, text: str, dose: str, route: str, reason: str) -> None:
    res = run(kb, [med(norm, "m1", text, dose=dose, timing="2/d", route=route)], age_years=D(40))
    c07 = res.check(CheckCode.C07)
    assert c07.status is CheckStatus.PARTIAL
    assert any(reason in r for r in c07.reasons), c07.reasons


def test_cumulative_incomplete_below_limit_is_partial(kb: InMemoryKB, norm: Normaliser) -> None:
    meds = [med(norm, "m1", "Synthamol 500", timing="2/d"), med(norm, "m2", "Synthocold", timing=None)]
    c07 = run(kb, meds, age_years=D(40)).check(CheckCode.C07)
    assert c07.findings == ()
    assert any("Cumulative daily paracetamol incomplete" in r for r in c07.reasons)


def test_dose_finding_details(kb: InMemoryKB, norm: Normaliser) -> None:
    (f,) = run(kb, [med(norm, "m1", "Synbrufen 400", dose="2 {tablet}", timing="4/d")],
               age_years=D(40)).check(CheckCode.C07).findings
    assert f.details["per_day"] == "3200 mg"
    assert f.details["max_daily"] == "2400 mg"


def test_age_group_mapping() -> None:
    assert age_group(None, D(18), D(65)) is None
    assert age_group(D(17), D(18), D(65)) is AgeGroup.PAEDIATRIC
    assert age_group(D(18), D(18), D(65)) is AgeGroup.ADULT
    assert age_group(D(65), D(18), D(65)) is AgeGroup.OLDER_ADULT


def test_prn_uses_timing_as_upper_bound(kb: InMemoryKB, norm: Normaliser) -> None:
    m = med(norm, "m1", "Synthamol 500", dose="2 {tablet}", timing="1/4h")
    m = m.model_copy(update={"dosage": m.dosage.model_copy(update={"as_needed": True})})
    (f,) = run(kb, [m], age_years=D(40)).check(CheckCode.C07).findings
    assert f.kind == "dose_daily"


# ------------------------------------------------------------------ golden harness helpers

def test_parse_helpers() -> None:
    assert parse_quantity("10 ml") == Quantity(value=D(10), unit="mL")
    assert parse_timing("1/8h") == Timing(frequency=1, period=D(8), period_unit="h")
    assert parse_timing("3/d") == Timing(frequency=3, period=D(1), period_unit="d")
    for bad in ("ten mg", ""):
        with pytest.raises(ValueError, match="bad quantity"):
            parse_quantity(bad)
    with pytest.raises(ValueError, match="bad timing"):
        parse_timing("thrice daily")


def test_load_suites_rejects_duplicates_and_invalid(tmp_path: Path) -> None:
    case = ("  - {id: X-1, title: t, author: a, reviewer: r, check: C01, meds: [{id: m1, text: x}],"
            " expect: {status: performed}}\n")
    (tmp_path / "a.yaml").write_text("suite: A\nkb_source: s\ncases:\n" + case, encoding="utf-8")
    (tmp_path / "b.yaml").write_text("suite: B\nkb_source: s\ncases:\n" + case, encoding="utf-8")
    with pytest.raises(KBIntegrityError) as exc:
        load_suites(tmp_path)
    assert "duplicate case id X-1" in exc.value.problems
    (tmp_path / "b.yaml").write_text("suite: B\n", encoding="utf-8")
    with pytest.raises(KBIntegrityError):
        load_suites(tmp_path)


def test_compare_reports_all_differences(kb: InMemoryKB, norm: Normaliser) -> None:
    case = GoldenCase.model_validate({
        "id": "T-1", "title": "t", "author": "a", "reviewer": "TODO(clinical-review)", "check": "C02",
        "meds": [{"id": "m1", "text": "Synfarin 5", "expect_resolution": "unresolved"},
                 {"id": "m2", "text": "Synaspirin 75"}],
        "expect": {"status": "partial", "reasons_contain": ["nope"],
                   "findings": [{"kind": "ddi", "ingredients": ["a", "b"], "meds": ["m1"], "severity": "minor"}]},
    })
    assert not case.reviewed
    inp, problems = build_input(case, norm)
    problems += compare(case, evaluate(inp, kb, POLICY))
    text = "\n".join(problems)
    assert "expected resolution unresolved" in text
    assert "status: expected partial" in text
    assert "missing finding" in text and "unexpected finding" in text
    assert "no reason containing 'nope'" in text
