"""Made-up training cases so the whole pipeline can be built and tested before real data exist.

Patients are drawn at random over the synthetic KB's products; the outcome comes from a hidden,
invented formula (older age, many medicines, antithrombotic + NSAID, sedative load, low kidney
function) plus noise. Nothing here is clinical knowledge: it only checks that training, sealing,
loading and shadow scoring work end to end. Every row is marked ``synthetic``, and a model trained
on them is refused in production.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

from knowledge_base.memory import InMemoryKB
from services.normalizer.models import Component, ResolutionStatus
from services.normalizer.units import Quantity
from services.rule_engine.inputs import (
    ActivityLabel,
    Condition,
    EngineInput,
    MedicationEntry,
    Observation,
    PatientContext,
    Sex,
)

AS_OF = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_ICD10 = "http://hl7.org/fhir/sid/icd-10"
_CONDITIONS = ("I10", "E11.9", "N18.3", "I48.91", "F32.9", "M19.90", "J44.9", "I50.9")


def _atc(kb: InMemoryKB, product_id: str) -> list[str]:
    out = []
    for pi in kb.product_ingredients(product_id):
        ing = kb.ingredients.get(pi.ingredient_id)
        if ing is not None and ing.atc_code is not None:
            out.append(str(ing.atc_code))
    return out


def case(rng: random.Random, kb: InMemoryKB, i: int) -> tuple[EngineInput, int]:
    """One made-up patient and their invented outcome (1 = harm event)."""
    products = sorted(kb.products)
    age = rng.choice([rng.randint(18, 64), rng.randint(65, 79), rng.randint(80, 95)])
    sex = rng.choice([Sex.FEMALE, Sex.MALE])
    n_meds = min(len(products), max(1, int(rng.expovariate(1 / 6))))
    chosen = rng.sample(products, n_meds)
    meds = tuple(
        MedicationEntry(
            entry_id=f"m{j}",
            display=kb.products[p].brand_name,
            activity=ActivityLabel.CONFIRMED_ACTIVE,
            resolution=ResolutionStatus.RESOLVED,
            product_id=p,
            components=tuple(Component(ingredient_id=pi.ingredient_id) for pi in kb.product_ingredients(p)),
        )
        for j, p in enumerate(chosen)
    )
    creat = round(rng.lognormvariate(math.log(1.0 + (age - 40) / 120), 0.35), 2)
    conditions = tuple(
        Condition(system=_ICD10, code=c) for c in rng.sample(_CONDITIONS, rng.randint(0, 4))
    )
    patient = PatientContext(
        age_years=Decimal(age),
        sex=sex,
        conditions=conditions,
        observations=(
            Observation(code="2160-0", value=Quantity(value=Decimal(str(creat)), unit="mg/dL"),
                        effective=AS_OF - dt.timedelta(days=rng.randint(1, 60))),
        ),
    )
    inp = EngineInput(as_of=AS_OF, medications=meds, patient=patient)

    atc = [a for p in chosen for a in _atc(kb, p)]
    antithrombotic = any(a.startswith("B01") for a in atc)
    nsaid = any(a.startswith("M01A") for a in atc)
    sedatives = sum(a.startswith(("N05", "N02A")) for a in atc)
    z = (-3.2 + 0.035 * (age - 60) + 0.12 * n_meds + 1.3 * (antithrombotic and nsaid)
         + 0.5 * sedatives + 0.9 * (creat > 1.8) + rng.gauss(0, 0.4))
    outcome = int(rng.random() < 1 / (1 + math.exp(-z)))
    return inp, outcome


def generate(kb: InMemoryKB, n: int, seed: int = 7) -> Iterator[dict[str, object]]:
    """Training rows: ``{"input": <EngineInput JSON>, "outcome": 0|1, "synthetic": true}``."""
    rng = random.Random(seed)  # noqa: S311  # nosec B311 (made-up data, not security relevant)
    for i in range(n):
        inp, y = case(rng, kb, i)
        yield {"input": inp.model_dump(mode="json"), "outcome": y, "synthetic": True}


def write(kb: InMemoryKB, path: Path, n: int, seed: int = 7) -> int:
    """Write ``n`` rows as JSON Lines; returns the number of positive outcomes."""
    positives = 0
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in generate(kb, n, seed):
            positives += int(row["outcome"] == 1)
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    return positives
