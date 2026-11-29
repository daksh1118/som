"""Performance budget: rule evaluation ≤ 20 ms for 30 medicines (specification §PERFORMANCE)."""

from __future__ import annotations

import datetime as dt
import statistics
import sys
import time
from decimal import Decimal as D

import pytest

from knowledge_base.memory import InMemoryKB
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    Allergy,
    AllergyHistory,
    DoseInstruction,
    EngineInput,
    MedicationEntry,
    Observation,
    PatientContext,
    Sex,
    Timing,
)
from services.rule_engine.policy import load_policy

BUDGET_MS = 20.0


def _instrumented() -> bool:
    """True under coverage/debug tracing, where timings are meaningless."""
    monitoring = getattr(sys, "monitoring", None)
    sysmon = monitoring is not None and monitoring.get_tool(monitoring.COVERAGE_ID) is not None
    return sys.gettrace() is not None or sysmon


def _input(kb: InMemoryKB) -> EngineInput:
    norm = Normaliser(kb)
    names = [p.brand_name for p in sorted(kb.products.values(), key=lambda p: p.id)]
    as_of = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
    meds = []
    for i in range(30):
        r = norm.resolve(names[i % len(names)])
        meds.append(MedicationEntry(
            entry_id=f"m{i:02d}", display=names[i % len(names)],
            activity=ActivityLabel.DRAFT if i % 3 else ActivityLabel.CONFIRMED_ACTIVE,
            resolution=r.status, product_id=r.product_id, components=r.components,
            dosage=DoseInstruction(dose=Quantity(value=D(1), unit="{tablet}"),
                                   timing=Timing(frequency=2, period=D(1)))))
    patient = PatientContext(
        age_years=D(72), sex=Sex.MALE, allergy_history=AllergyHistory.AVAILABLE,
        allergies=(Allergy(record_id="a1", allergy_class_code="cls.penicillins"),
                   Allergy(record_id="a2", ingredient_id="ing.ibuprofen")),
        observations=(Observation(code="2160-0", value=Quantity(value=D("1.9"), unit="mg/dL"),
                                  effective=as_of - dt.timedelta(days=3)),
                      Observation(code="29463-7", value=Quantity(value=D(64), unit="kg"),
                                  effective=as_of - dt.timedelta(days=3))))
    return EngineInput(as_of=as_of, medications=tuple(meds), patient=patient)


@pytest.mark.perf
@pytest.mark.skipif(_instrumented(), reason="timing is not meaningful under coverage; CI runs this uninstrumented")
def test_rule_evaluation_30_meds_within_budget(kb: InMemoryKB) -> None:
    inp = _input(kb)
    policy = load_policy()
    evaluate(inp, kb, policy)  # warm-up
    # Best of three rounds: filters transient interference from other processes on shared
    # machines while still requiring 95 % of one full round to be within budget.
    rounds = []
    for _ in range(3):
        samples = []
        for _ in range(40):
            t0 = time.perf_counter()
            res = evaluate(inp, kb, policy)
            samples.append((time.perf_counter() - t0) * 1000)
        rounds.append((statistics.quantiles(samples, n=20)[-1], statistics.median(samples)))
    p95, median = min(rounds)
    print(f"\nrule evaluation, 30 meds: best-round median {median:.2f} ms, p95 {p95:.2f} ms "  # noqa: T201
          f"(round p95s: {', '.join(f'{r[0]:.1f}' for r in rounds)}), {len(res.findings)} findings")
    assert p95 <= BUDGET_MS
