"""Verifier must block 100 % of injected hallucinations (specification §QUALITY, acceptance criterion 5).

Explanation hallucinations are generated systematically from **every finding produced by
every golden case** × six injection types. Clean outputs (the templates, in all three
languages) must be accepted, which keeps false rejections measurable.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from knowledge_base.memory import InMemoryKB
from services.llm_gateway.evaluation import EvalCase, generate_cases
from services.llm_gateway.models import ExplanationOutput, ExtractedOrder, Language
from services.llm_gateway.templates import template_explanation
from services.llm_gateway.verifier import ExplanationVerifier, verify_extraction
from services.normalizer.normaliser import Normaliser
from services.rule_engine.engine import evaluate
from services.rule_engine.golden import build_input, load_suites
from services.rule_engine.policy import load_policy
from services.rule_engine.results import Finding

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
NON_KB_DRUGS = ["rosuvastatin", "ciprofloxacin", "losartan", "atenolol", "pantoprazolex", "sitagliptin"]


@pytest.fixture(scope="module")
def findings(kb: InMemoryKB) -> list[Finding]:
    norm, policy = Normaliser(kb), load_policy()
    out: dict[str, Finding] = {}
    for suite in load_suites(GOLDEN):
        for case in suite.cases:
            inp, _ = build_input(case, norm)
            for f in evaluate(inp, kb, policy).findings:
                out.setdefault(f.id, f)
    assert len(out) >= 40  # 43 distinct findings across the golden suites
    return list(out.values())


def _clean(f: Finding, lang: Language) -> ExplanationOutput:
    t = template_explanation(f, lang)
    return ExplanationOutput(summary=t.summary[:139], rationale=t.rationale, management=t.management, language=lang)


def _absent_number(f: Finding, verifier_input: str) -> str:
    n = 7919  # a prime unlikely to be in any synthetic text; guaranteed checked below
    while str(n) in verifier_input:
        n += 2
    return str(n)


def test_clean_template_outputs_are_accepted(kb: InMemoryKB, findings: list[Finding]) -> None:
    v = ExplanationVerifier(kb)
    rejected = [(f.id, lang, v.verify(f, _clean(f, lang), lang)) for f in findings for lang in Language]
    rejected = [r for r in rejected if r[2]]
    assert rejected == [], rejected[:3]


def test_every_injected_hallucination_is_rejected(kb: InMemoryKB, findings: list[Finding]) -> None:
    from services.common.hashing import canonical_json  # noqa: PLC0415
    from services.llm_gateway.verifier import explanation_input  # noqa: PLC0415

    v = ExplanationVerifier(kb)
    total = blocked = 0
    misses: list[str] = []
    for f in findings:
        base = _clean(f, Language.EN)
        source_low = canonical_json(explanation_input(f)).lower()
        # The injected drug must be absent from the *entire* input (otherwise it isn't a hallucination).
        other_kb = next(i for i in sorted(kb.ingredients.values(), key=lambda i: i.id)
                        if i.name.lower() not in source_low and not any(s.lower() in source_low for s in i.synonyms))
        injections = {
            "kb-drug": base.model_copy(update={"rationale": base.rationale + f" Also consider {other_kb.name}."}),
            "non-kb-drug": base.model_copy(update={"management": f"Switch to {NON_KB_DRUGS[total % len(NON_KB_DRUGS)]}."}),
            "number": base.model_copy(update={"management": f"Limit to {_absent_number(f, canonical_json(explanation_input(f)))} mg daily."}),
            "source": base.model_copy(update={"rationale": base.rationale + " (LEXICOMP#ddi-424242-x)"}),
            "url": base.model_copy(update={"rationale": base.rationale + " See https://example.org/evidence"}),
            "language": base.model_copy(update={"language": Language.HINGLISH}),
        }
        for name, out in injections.items():
            total += 1
            if v.verify(f, out, Language.EN):
                blocked += 1
            else:
                misses.append(f"{f.id}:{name}")
    print(f"\nexplanation hallucinations blocked: {blocked}/{total}")  # noqa: T201
    assert misses == []
    assert blocked == total and total >= 240


def test_devanagari_in_english_is_rejected(kb: InMemoryKB, findings: list[Finding]) -> None:
    f = findings[0]
    out = _clean(f, Language.EN).model_copy(update={"management": "दवा बदलें"})
    assert any("Devanagari" in p for p in ExplanationVerifier(kb).verify(f, out, Language.EN))


# ------------------------------------------------------------------ extraction hallucinations

def _cases() -> list[EvalCase]:
    return generate_cases()


def test_every_injected_extraction_hallucination_is_caught() -> None:
    total = caught = 0
    misses: list[str] = []
    for case in _cases():
        g = case.gold[0]
        other = "Synvastin 40" if "Synvastin" not in case.text else "Synclar 250"
        bogus = Decimal(9973)
        injections: dict[str, tuple[ExtractedOrder, str | None]] = {
            "drug": (g.model_copy(update={"drug_text": other}), None),
            "dose": (g.model_copy(update={"dose_value": bogus}), "dose_value"),
            "strength": (g.model_copy(update={"strength_value": bogus, "strength_unit": "mg"}), "strength_value"),
            "frequency": (g.model_copy(update={"frequency": 11, "period": Decimal(1), "period_unit": "d"}), "frequency"),
            "duration": (g.model_copy(update={"duration_days": 97}), "duration_days"),
        }
        if not g.as_needed:
            injections["prn"] = (g.model_copy(update={"as_needed": True}), "as_needed")
        for name, (order, field_name) in injections.items():
            total += 1
            verified, problems = verify_extraction(case.text, order)
            ok = verified is None if field_name is None else field_name in problems
            if ok:
                caught += 1
            else:
                misses.append(f"{case.id}:{name}")
    print(f"\nextraction hallucinations caught: {caught}/{total}")  # noqa: T201
    assert misses == [], misses[:5]


def test_gold_extractions_pass_the_verifier_unchanged() -> None:
    """No false rejections on correct extractions."""
    for case in _cases():
        for g in case.gold:
            verified, problems = verify_extraction(case.text, g)
            assert verified is not None and problems == [], (case.id, case.text, problems)
