"""Runs every golden case as its own test, plus suite-level coverage requirements."""

from __future__ import annotations

from pathlib import Path

import pytest

from knowledge_base.domain import KBBundle
from knowledge_base.memory import InMemoryKB
from services.normalizer.normaliser import Normaliser
from services.rule_engine.checks import IMPLEMENTED
from services.rule_engine.golden import GoldenCase, GoldenSuiteGate, load_suites, run_case
from services.rule_engine.policy import load_policy

GOLDEN_DIR = Path(__file__).resolve().parent
SUITES = load_suites(GOLDEN_DIR)
CASES = [c for s in SUITES for c in s.cases]
POLICY = load_policy()


@pytest.fixture(scope="module")
def normaliser(kb: InMemoryKB) -> Normaliser:
    return Normaliser(kb)


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_golden_case(case: GoldenCase, kb: InMemoryKB, normaliser: Normaliser) -> None:
    outcome = run_case(case, kb, normaliser, POLICY)
    assert outcome.passed, "\n".join(outcome.problems)


@pytest.mark.parametrize("code", sorted(IMPLEMENTED))
def test_at_least_20_cases_per_implemented_check(code: object) -> None:
    assert sum(1 for c in CASES if c.check == code) >= 20


def test_every_case_has_author_and_reviewer_field() -> None:
    for c in CASES:
        assert c.author
        assert c.reviewer, c.id


def test_suite_covers_required_categories() -> None:
    tags = {t for c in CASES for t in c.tags}
    for required in ("positive", "negative", "missing-data", "fdc", "units", "elderly", "pregnancy"):
        assert required in tags, required


def test_gate_passes_on_fixture(bundle: KBBundle) -> None:
    result = GoldenSuiteGate(GOLDEN_DIR, POLICY)(bundle)
    assert result.passed, result.detail


def test_gate_rejects_other_kb_source(bundle: KBBundle) -> None:
    other = bundle.model_copy(update={"manifest": bundle.manifest.model_copy(update={"source_name": "Vendor X"})})
    result = GoldenSuiteGate(GOLDEN_DIR, POLICY)(other)
    assert not result.passed
    assert "no golden suite" in result.detail


def test_gate_requires_signoff_for_real_releases(bundle: KBBundle) -> None:
    real = bundle.model_copy(update={"manifest": bundle.manifest.model_copy(update={"synthetic": False})})
    result = GoldenSuiteGate(GOLDEN_DIR, POLICY)(real)
    assert not result.passed
    assert "lack pharmacist sign-off" in result.detail


def test_gate_fails_when_kb_regresses(bundle: KBBundle) -> None:
    """Dropping an interaction from a release must fail activation."""
    content = bundle.content.model_copy(update={"interactions": bundle.content.interactions[1:]})
    broken = bundle.model_copy(update={"content": content})
    result = GoldenSuiteGate(GOLDEN_DIR, POLICY)(broken)
    assert not result.passed


def test_gate_requires_minimum_cases(bundle: KBBundle, tmp_path: Path) -> None:
    (tmp_path / "one.yaml").write_text(
        (GOLDEN_DIR / "c01_duplication.yaml").read_text(encoding="utf-8").split("  - id: C01-002")[0],
        encoding="utf-8",
    )
    result = GoldenSuiteGate(tmp_path, POLICY)(bundle)
    assert not result.passed
    assert "fewer than 20 cases" in result.detail


def test_gate_reports_invalid_suite(bundle: KBBundle, tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("suite: X\n", encoding="utf-8")
    assert not GoldenSuiteGate(tmp_path, POLICY)(bundle).passed
    assert not GoldenSuiteGate(tmp_path / "missing", POLICY)(bundle).passed
