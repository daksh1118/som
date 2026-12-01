"""Feature extraction: one check (engine input + rule result) → a fixed, named vector of numbers.

"Generic": medicines enter only through their ATC class (anatomical group and a few high-risk
pharmacological classes), never by product or brand, so the same model works for any medicine the
KB maps to an ATC code. Deterministic and versioned: a model records the feature-set version it
was trained on and is refused by a different one.

No identifiers are used or produced (no ids, names, dates, free text).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Final

from knowledge_base.memory import InMemoryKB
from services.rule_engine.checks.c05_renal import current_egfr
from services.rule_engine.inputs import EngineInput, Sex
from services.rule_engine.policy import CheckPolicy
from services.rule_engine.results import CheckStatus, EngineResult

FEATURE_SET_VERSION: Final = "rf-1"

#: ATC level 1 (anatomical main groups).
ATC_GROUPS: Final = ("A", "B", "C", "D", "G", "H", "J", "L", "M", "N", "P", "R", "S", "V")

#: ATC prefixes of classes often involved in medicine-related harm in older, multimorbid patients.
#: TODO(clinical-review): class list chosen for the pipeline; confirm before real training.
RISK_CLASSES: Final = {
    "antithrombotic": "B01",
    "opioid": "N02A",
    "psycholeptic": "N05",
    "psychoanaleptic": "N06",
    "antiepileptic": "N03",
    "nsaid": "M01A",
    "antidiabetic": "A10",
    "diuretic": "C03",
    "ras_agent": "C09",
    "cardiac_therapy": "C01",
}

FEATURE_NAMES: Final[tuple[str, ...]] = (
    "age_decades",
    "age_missing",
    "age_65_plus",
    "age_80_plus",
    "sex_female",
    "n_medicines",
    "n_ingredients",
    "n_unmapped_medicines",
    "polypharmacy_5_plus",
    "polypharmacy_10_plus",
    *(f"atc_{g}" for g in ATC_GROUPS),
    *(f"class_{c}" for c in RISK_CLASSES),
    "n_same_class_pairs",
    "n_conditions",
    "conditions_missing",
    "egfr_below_60",
    "egfr_below_30",
    "egfr_missing",
    "rule_findings",
    "rule_major_or_worse",
    "rule_checks_incomplete",
)

_MAJOR: Final = frozenset({"contraindicated", "major"})


def extract(inp: EngineInput, kb: InMemoryKB, policy: CheckPolicy, result: EngineResult | None) -> dict[str, float]:
    """Feature values for one check, keyed by :data:`FEATURE_NAMES` (every name present)."""
    f: dict[str, float] = dict.fromkeys(FEATURE_NAMES, 0.0)
    p = inp.patient

    if p.age_years is None:
        f["age_missing"] = 1.0
    else:
        age = float(p.age_years)
        f["age_decades"] = age / 10
        f["age_65_plus"] = float(age >= 65)
        f["age_80_plus"] = float(age >= 80)
    f["sex_female"] = float(p.sex is Sex.FEMALE)

    _medicine_features(f, inp, kb, policy)

    if p.conditions_available:
        f["n_conditions"] = float(sum(1 for c in p.conditions if c.clinical_status == "active"))
    else:
        f["conditions_missing"] = 1.0

    egfr = current_egfr(inp, policy) if p.labs_available else None
    if egfr is None:
        f["egfr_missing"] = 1.0
    else:
        f["egfr_below_60"] = float(egfr < Decimal(60))
        f["egfr_below_30"] = float(egfr < Decimal(30))

    if result is not None:
        f["rule_findings"] = float(len(result.findings))
        f["rule_major_or_worse"] = float(sum(1 for x in result.findings if x.severity.value in _MAJOR))
        f["rule_checks_incomplete"] = float(any(r.status is not CheckStatus.PERFORMED for r in result.checks))
    return f


def _medicine_features(f: dict[str, float], inp: EngineInput, kb: InMemoryKB, policy: CheckPolicy) -> None:
    """Counts over current medicines (same selection as C14) and their ATC classes."""
    labels = set(policy.current_activity_labels)
    current = [m for m in inp.medications if m.activity in labels]
    superseded = {m.replaces for m in current if m.replaces}
    current = [m for m in current if m.entry_id not in superseded]
    f["n_medicines"] = float(len(current))
    f["polypharmacy_5_plus"] = float(len(current) >= 5)
    f["polypharmacy_10_plus"] = float(len(current) >= 10)

    ingredients = sorted({i for m in current for i in m.ingredient_ids})
    f["n_ingredients"] = float(len(ingredients))
    f["n_unmapped_medicines"] = float(sum(1 for m in current if not m.ingredient_ids))
    atc_codes = [a for a in (_atc(kb, i) for i in ingredients) if a]
    for code in atc_codes:
        if code[0] in ATC_GROUPS:
            f[f"atc_{code[0]}"] += 1
        for name, prefix in RISK_CLASSES.items():
            if code.startswith(prefix):
                f[f"class_{name}"] += 1
    level4: dict[str, int] = {}
    for code in atc_codes:
        if len(code) >= 5:
            level4[code[:5]] = level4.get(code[:5], 0) + 1
    f["n_same_class_pairs"] = float(sum(n * (n - 1) // 2 for n in level4.values()))


def _atc(kb: InMemoryKB, ingredient_id: str) -> str | None:
    ing = kb.ingredients.get(ingredient_id)
    return None if ing is None or ing.atc_code is None else str(ing.atc_code)


def vector(features: Mapping[str, float], names: tuple[str, ...] = FEATURE_NAMES) -> list[float]:
    """Values in ``names`` order (missing names → error: the feature set must match exactly)."""
    return [float(features[n]) for n in names]
