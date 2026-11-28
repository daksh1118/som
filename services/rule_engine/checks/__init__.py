"""Check registry: implemented checks by catalogue code."""

from __future__ import annotations

from services.rule_engine.checks import c01_duplication, c02_interactions, c03_allergy, c05_renal, c07_dose
from services.rule_engine.checks.base import Check
from services.rule_engine.results import CheckCode

IMPLEMENTED: dict[CheckCode, Check] = {
    CheckCode.C01: c01_duplication.evaluate,
    CheckCode.C02: c02_interactions.evaluate,
    CheckCode.C03: c03_allergy.evaluate,
    CheckCode.C05: c05_renal.evaluate,
    CheckCode.C07: c07_dose.evaluate,
}

#: Delivery phase for each not-yet-implemented check (shown in NOT_PERFORMED reasons).
PLANNED_PHASE: dict[CheckCode, int] = {c: 6 for c in CheckCode if c not in IMPLEMENTED}
