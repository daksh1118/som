"""Check registry: implemented checks by catalogue code (all 14 since engine 0.4.0)."""

from __future__ import annotations

from services.rule_engine.checks import (
    c01_duplication,
    c02_interactions,
    c03_allergy,
    c04_drug_disease,
    c05_renal,
    c06_hepatic,
    c07_dose,
    c08_older_adult,
    c09_c10_burden,
    c11_to_c14,
)
from services.rule_engine.checks.base import Check
from services.rule_engine.results import CheckCode

IMPLEMENTED: dict[CheckCode, Check] = {
    CheckCode.C01: c01_duplication.evaluate,
    CheckCode.C02: c02_interactions.evaluate,
    CheckCode.C03: c03_allergy.evaluate,
    CheckCode.C04: c04_drug_disease.evaluate,
    CheckCode.C05: c05_renal.evaluate,
    CheckCode.C06: c06_hepatic.evaluate,
    CheckCode.C07: c07_dose.evaluate,
    CheckCode.C08: c08_older_adult.evaluate,
    CheckCode.C09: c09_c10_burden.evaluate_acb,
    CheckCode.C10: c09_c10_burden.evaluate_qt,
    CheckCode.C11: c11_to_c14.evaluate_lab_drug,
    CheckCode.C12: c11_to_c14.evaluate_pregnancy,
    CheckCode.C13: c11_to_c14.evaluate_aware,
    CheckCode.C14: c11_to_c14.evaluate_polypharmacy,
}

#: Delivery phase for any not-yet-implemented check (none remain).
PLANNED_PHASE: dict[CheckCode, int] = {c: 0 for c in CheckCode if c not in IMPLEMENTED}
