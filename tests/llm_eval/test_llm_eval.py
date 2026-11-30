"""LLM evaluation set: ≥ 200 free-text orders (English + Hinglish) with gold extractions.

* The rule-based baseline is always evaluated (regression floor + report in ``reports/``).
* The real model is evaluated when ``SOM_LLM_EVAL_URL`` points at the vLLM server
  (``SOM_LLM_EVAL_MODEL`` names the model). The scores reported are for verified output.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from knowledge_base.loader import parse_yaml
from knowledge_base.memory import InMemoryKB
from services.common.config import LLMSettings
from services.llm_gateway.client import OpenAICompatibleClient
from services.llm_gateway.evaluation import EvalCase, generate_cases, render, score
from services.llm_gateway.gateway import LLMGateway
from services.llm_gateway.models import ExtractedOrder
from services.llm_gateway.rule_extractor import extract
from services.normalizer.normaliser import Normaliser

HERE = Path(__file__).resolve().parent
REPORTS = HERE.parents[1] / "reports"


def handwritten() -> list[EvalCase]:
    return [EvalCase.model_validate(c) for c in parse_yaml((HERE / "handwritten.yaml").read_text(encoding="utf-8"))]


def all_cases() -> list[EvalCase]:
    return [*generate_cases(), *handwritten()]


def test_dataset_size_languages_and_determinism() -> None:
    cases = all_cases()
    assert len(cases) >= 200
    assert {c.language for c in cases} >= {"en", "hinglish"}
    assert sum(c.language == "hinglish" for c in cases) >= 40
    assert [c.text for c in generate_cases()] == [c.text for c in generate_cases()]
    assert len({c.id for c in cases}) == len(cases)


def test_rule_baseline_report_and_floor() -> None:
    gen = score(generate_cases(), extract)
    hw = score(handwritten(), extract)
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "llm_eval_baseline.md").write_text(
        render(gen, "Rule-based baseline — generated set (vocabulary coverage, not real-world accuracy)")
        + "\n" + render(hw, "Rule-based baseline — handwritten set"), encoding="utf-8")
    # Regression floors (current: generated 100 % exact; handwritten 23/30 exact).
    assert gen.exact_cases == gen.cases
    assert hw.exact_cases >= 23
    for name in ("drug_text", "frequency", "dose_value"):
        assert hw.fields[name].precision >= 0.85, name


@pytest.mark.skipif(not os.environ.get("SOM_LLM_EVAL_URL"), reason="set SOM_LLM_EVAL_URL to evaluate the real model")
def test_llm_extraction_eval(kb: InMemoryKB) -> None:  # pragma: no cover - needs a model server
    settings = LLMSettings(base_url=os.environ["SOM_LLM_EVAL_URL"], model=os.environ.get("SOM_LLM_EVAL_MODEL", "x"),
                           extraction_timeout_s=30)
    gateway = LLMGateway(settings, OpenAICompatibleClient(settings))
    norm = Normaliser(kb)

    def run(text: str) -> list[ExtractedOrder]:
        res = asyncio.run(gateway.extract_orders(text, norm))
        return [d.order for d in res.drafts]

    rep = score(all_cases(), run)
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "llm_eval_model.md").write_text(render(rep, f"LLM extraction — {settings.model}"), encoding="utf-8")
    assert rep.cases >= 200
