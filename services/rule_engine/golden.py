"""Golden clinical test suite: case format, runner and KB activation gate.

A suite file is YAML::

    suite: C01
    kb_source: "SOM synthetic fixture"      # must equal the release's source_name
    cases:
      - id: C01-001
        title: ...
        author: ...
        reviewer: TODO(clinical-review)     # pharmacist sign-off
        check: C01
        patient: {age: 45, sex: female, labs: [...], allergies: [...]}
        meds:
          - {id: m1, text: Synthamol 500, label: confirmed_active, dose: "1 {tablet}", timing: "3/d"}
        expect:
          status: performed
          findings: [{kind: duplicate_ingredient, ingredients: [ing.paracetamol], meds: [m1, m2], severity: major}]

Matching is **exact**: the expected set of findings for the case's check must equal the
actual set (kind, ingredients, medicines, severity), so negatives are tested as strictly
as positives. Medicines go through the real normaliser, so the suite also exercises S4.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from knowledge_base.domain import KBBundle, Severity
from knowledge_base.loader import parse_yaml
from knowledge_base.memory import InMemoryKB
from knowledge_base.repository import GateResult
from services.common.errors import KBIntegrityError
from services.normalizer.models import ResolutionStatus
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity, canonical_unit
from services.rule_engine.checks import IMPLEMENTED
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    Allergy,
    AllergyCriticality,
    AllergyHistory,
    AllergyVerification,
    Condition,
    DoseInstruction,
    EngineInput,
    Hierarchy,
    MedicationEntry,
    Observation,
    PatientContext,
    Sex,
    Timing,
)
from services.rule_engine.policy import LoadedPolicy
from services.rule_engine.results import CheckCode, CheckStatus, EngineResult

DEFAULT_AS_OF = dt.datetime(2026, 11, 28, 9, 0, tzinfo=dt.UTC)
UNREVIEWED = "TODO(clinical-review)"
_QTY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(\S+)\s*$")
_TIMING = re.compile(r"^\s*(\d+)\s*/\s*(\d+(?:\.\d+)?)?\s*(min|h|d|wk|mo)\s*$")


class _G(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GoldenLab(_G):
    """A lab/vital result ``days_ago`` before ``as_of``."""

    code: str
    value: Decimal
    unit: str
    days_ago: Decimal = Decimal(1)
    status: str = "final"


class GoldenAllergy(_G):
    """An allergy record (mapped by ingredient id / class code, or unmapped text)."""

    id: str
    ingredient: str | None = None
    class_code: str | None = None
    text: str = ""
    verification: AllergyVerification = AllergyVerification.CONFIRMED
    criticality: AllergyCriticality | None = None
    clinical_status: str = "active"


class GoldenCondition(_G):
    """A coded condition (ICD-10 by default)."""

    code: str
    system: str = "http://hl7.org/fhir/sid/icd-10"
    status: str = "active"
    #: SNOMED supertypes as supplied by the terminology service (S4).
    ancestors: tuple[str, ...] = ()
    hierarchy: Hierarchy = Hierarchy.NOT_USED


class GoldenPatient(_G):
    """Patient facts for a case."""

    age: Decimal | None = Decimal(45)
    sex: Sex = Sex.FEMALE
    allergy_history: AllergyHistory = AllergyHistory.AVAILABLE
    allergies: tuple[GoldenAllergy, ...] = ()
    labs: tuple[GoldenLab, ...] = ()
    history_available: bool = True
    labs_available: bool = True
    conditions: tuple[GoldenCondition, ...] = ()
    conditions_available: bool = True
    pregnant: bool | None = None
    lactating: bool | None = None


class GoldenMed(_G):
    """A medicine as a prescriber would describe it."""

    id: str
    text: str | None = None
    code: str | None = None
    strength: str | None = None
    label: ActivityLabel = ActivityLabel.DRAFT
    dose: str | None = None
    timing: str | None = None
    prn: bool = False
    max_per_day: Decimal | None = None
    route: str = "oral"
    replaces: str | None = None
    indications: tuple[str, ...] = ()
    expect_resolution: ResolutionStatus | None = None


class ExpectedFinding(_G):
    """Identity of an expected finding."""

    kind: str
    ingredients: tuple[str, ...]
    meds: tuple[str, ...]
    severity: Severity


class GoldenExpect(_G):
    """Expected result for the case's check."""

    status: CheckStatus
    findings: tuple[ExpectedFinding, ...] = ()
    reasons_contain: tuple[str, ...] = ()


class GoldenCase(_G):
    """One golden case."""

    id: str
    title: str
    author: str
    reviewer: str
    check: CheckCode
    tags: tuple[str, ...] = ()
    as_of: dt.datetime = DEFAULT_AS_OF
    patient: GoldenPatient = GoldenPatient()
    meds: tuple[GoldenMed, ...] = Field(min_length=1)
    expect: GoldenExpect

    @property
    def reviewed(self) -> bool:
        """True once a pharmacist has signed the case off."""
        return bool(self.reviewer) and UNREVIEWED not in self.reviewer


class GoldenSuite(_G):
    """One suite file."""

    suite: str
    kb_source: str
    cases: tuple[GoldenCase, ...]
    #: YAML anchor definitions shared by cases (ignored by the runner).
    x_panels: Any = Field(default=None, alias="x-panels")


@dataclass(frozen=True, slots=True)
class CaseOutcome:
    """Pass/fail of one case with human-readable differences."""

    case_id: str
    passed: bool
    problems: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SuiteReport:
    """Outcome of running suites against one KB release."""

    outcomes: tuple[CaseOutcome, ...]
    cases_per_check: dict[CheckCode, int] = field(default_factory=dict)

    @property
    def failed(self) -> tuple[CaseOutcome, ...]:
        """Failing cases."""
        return tuple(o for o in self.outcomes if not o.passed)


# ------------------------------------------------------------------ parsing helpers

def parse_quantity(text: str) -> Quantity:
    """``"1 {tablet}"`` / ``"650 mg"`` / ``"10 mL"`` → Quantity."""
    m = _QTY.match(text)
    if not m:
        raise ValueError(f"bad quantity {text!r}")
    return Quantity(value=Decimal(m.group(1)), unit=canonical_unit(m.group(2)))


def parse_timing(text: str) -> Timing:
    """``"3/d"`` → 3 per day; ``"1/8h"`` → once every 8 h; ``"2/wk"``."""
    m = _TIMING.match(text)
    if not m:
        raise ValueError(f"bad timing {text!r}")
    return Timing(frequency=int(m.group(1)), period=Decimal(m.group(2) or 1), period_unit=m.group(3))


def load_suites(directory: Path) -> list[GoldenSuite]:
    """Load every ``*.yaml`` suite under ``directory`` (recursively, sorted).

    Raises:
        KBIntegrityError: invalid files or duplicate case ids.
    """
    suites: list[GoldenSuite] = []
    problems: list[str] = []
    for file in sorted(directory.rglob("*.yaml")):
        try:
            suites.append(GoldenSuite.model_validate(parse_yaml(file.read_text(encoding="utf-8"))))
        except ValidationError as exc:
            problems += [f"{file.name}: {'/'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    ids = Counter(c.id for s in suites for c in s.cases)
    problems += [f"duplicate case id {i}" for i, n in ids.items() if n > 1]
    if problems:
        raise KBIntegrityError("Golden suite failed validation", problems)
    return suites


# ------------------------------------------------------------------ execution

def build_input(case: GoldenCase, normaliser: Normaliser) -> tuple[EngineInput, list[str]]:
    """Turn a case into an :class:`EngineInput` via the real normaliser."""
    problems: list[str] = []
    meds = []
    for gm in case.meds:
        res = normaliser.resolve(text=gm.text, code=gm.code,
                                 strength=parse_quantity(gm.strength) if gm.strength else None)
        if gm.expect_resolution is not None and res.status is not gm.expect_resolution:
            problems.append(f"{gm.id}: expected resolution {gm.expect_resolution.value}, got {res.status.value}")
        meds.append(MedicationEntry(
            entry_id=gm.id, display=gm.text or gm.code or gm.id, activity=gm.label, resolution=res.status,
            product_id=res.product_id, components=res.components, route=gm.route, replaces=gm.replaces,
            indication_codes=gm.indications,
            dosage=DoseInstruction(dose=parse_quantity(gm.dose) if gm.dose else None,
                                   timing=parse_timing(gm.timing) if gm.timing else None,
                                   as_needed=gm.prn, max_administrations_per_day=gm.max_per_day),
        ))
    p = case.patient
    patient = PatientContext(
        age_years=p.age, sex=p.sex, allergy_history=p.allergy_history, history_available=p.history_available,
        labs_available=p.labs_available,
        conditions_available=p.conditions_available,
        pregnant=p.pregnant,
        lactating=p.lactating,
        conditions=tuple(
            Condition(
                system=c.system,
                code=c.code,
                clinical_status=c.status,
                ancestors=c.ancestors,
                hierarchy=c.hierarchy,
            )
            for c in p.conditions
        ),
        allergies=tuple(Allergy(record_id=a.id, ingredient_id=a.ingredient, allergy_class_code=a.class_code,
                                display=a.text, verification=a.verification, criticality=a.criticality,
                                clinical_status=a.clinical_status) for a in p.allergies),
        observations=tuple(Observation(code=lab.code, value=Quantity(value=lab.value, unit=lab.unit),
                                       effective=case.as_of - dt.timedelta(days=float(lab.days_ago)),
                                       status=lab.status) for lab in p.labs),
    )
    return EngineInput(as_of=case.as_of, medications=tuple(meds), patient=patient), problems


def compare(case: GoldenCase, res: EngineResult) -> list[str]:
    """Differences between expected and actual results for ``case.check``."""
    actual = res.check(case.check)
    problems: list[str] = []
    if actual.status is not case.expect.status:
        problems.append(f"status: expected {case.expect.status.value}, got {actual.status.value} "
                        f"(reasons: {list(actual.reasons)})")
    want = Counter((f.kind, tuple(sorted(f.ingredients)), tuple(sorted(f.meds)), f.severity)
                   for f in case.expect.findings)
    got = Counter((f.kind, f.ingredient_ids, tuple(m.entry_id for m in f.medicines), f.severity)
                  for f in actual.findings)
    problems += [f"missing finding {k}" for k in sorted((want - got).elements(), key=str)]
    problems += [f"unexpected finding {k}" for k in sorted((got - want).elements(), key=str)]
    problems += [f"no reason containing {fragment!r} (reasons: {list(actual.reasons)})"
                 for fragment in case.expect.reasons_contain if not any(fragment in r for r in actual.reasons)]
    return problems


def run_case(case: GoldenCase, kb: InMemoryKB, normaliser: Normaliser, policy: LoadedPolicy) -> CaseOutcome:
    """Run one case."""
    inp, problems = build_input(case, normaliser)
    problems += compare(case, evaluate(inp, kb, policy))
    return CaseOutcome(case.id, not problems, tuple(problems))


def run_suites(suites: list[GoldenSuite], kb: InMemoryKB, policy: LoadedPolicy) -> SuiteReport:
    """Run every case of every suite."""
    normaliser = Normaliser(kb)
    outcomes = tuple(run_case(c, kb, normaliser, policy) for s in suites for c in s.cases)
    per_check = Counter(c.check for s in suites for c in s.cases)
    return SuiteReport(outcomes, dict(per_check))


class GoldenSuiteGate:
    """KB activation gate: every golden case must pass against the candidate release.

    It also fails if the suite was written for a different KB source, if any implemented
    check has fewer than ``min_cases_per_check`` cases, or, for non-synthetic releases,
    if any case lacks pharmacist sign-off.
    """

    name = "golden-suite"

    def __init__(self, directory: Path, policy: LoadedPolicy, min_cases_per_check: int = 20) -> None:
        self._dir = directory
        self._policy = policy
        self._min = min_cases_per_check

    def __call__(self, bundle: KBBundle) -> GateResult:
        """Evaluate the gate."""
        try:
            suites = load_suites(self._dir) if self._dir.is_dir() else []
        except KBIntegrityError as exc:
            return GateResult(self.name, False, f"suite invalid: {exc.problems[:3]}")
        suites = [s for s in suites if s.kb_source == bundle.manifest.source_name]
        if not suites:
            return GateResult(self.name, False, f"no golden suite for KB source {bundle.manifest.source_name!r}")
        kb = InMemoryKB.from_bundle(bundle, release_id="candidate")
        report = run_suites(suites, kb, self._policy)
        short = [c for c in IMPLEMENTED if report.cases_per_check.get(c, 0) < self._min]
        unreviewed = [c.id for s in suites for c in s.cases if not c.reviewed]
        problems = [f"{o.case_id}: {o.problems[0]}" for o in report.failed]
        if short:
            problems.append(f"fewer than {self._min} cases for {[c.value for c in short]}")
        if unreviewed and not bundle.manifest.synthetic:
            problems.append(f"{len(unreviewed)} case(s) lack pharmacist sign-off")
        if problems:
            return GateResult(self.name, False, "; ".join(problems[:5]))
        return GateResult(self.name, True, f"{len(report.outcomes)} cases passed")
