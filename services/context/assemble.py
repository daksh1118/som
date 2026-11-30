"""FetchedContext → (PatientContext, reconciled history entries). Pure."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from knowledge_base.memory import InMemoryKB
from services.context.mapping import (
    age_years,
    facility_of,
    map_allergies,
    map_conditions,
    map_dispenses,
    map_observations,
    map_requests,
    map_statements,
    pregnancy_status,
    sex,
)
from services.context.reconciliation import reconcile
from services.context.service import FetchedContext
from services.normalizer.normaliser import Normaliser
from services.rule_engine.inputs import Allergy, AllergyHistory, MedicationEntry, PatientContext, Sex


@dataclass(frozen=True, slots=True)
class AssembledContext:
    """Engine-ready patient context plus reconciled medication history."""

    patient: PatientContext
    history: tuple[MedicationEntry, ...]
    facility_ref: str | None
    warnings: tuple[str, ...]


def assemble(
    fetched: FetchedContext, kb: InMemoryKB, normaliser: Normaliser, as_of: dt.datetime, grace_days: Decimal
) -> AssembledContext:
    """Map and reconcile. Sources marked unavailable become explicit availability flags."""
    res, inc, missing = fetched.resources, fetched.included, fetched.unavailable
    p = fetched.patient or {}
    allergies: tuple[Allergy, ...] = ()
    if "AllergyIntolerance" in missing:
        allergy_history = AllergyHistory.UNAVAILABLE
    else:
        allergy_history, allergies = map_allergies(res.get("AllergyIntolerance", []), kb, normaliser)
    records = [
        *map_requests(res.get("MedicationRequest", []), inc),
        *map_dispenses(res.get("MedicationDispense", []), inc),
        *map_statements(res.get("MedicationStatement", []), inc),
    ]
    history = reconcile(records, normaliser, as_of, grace_days) if fetched.history_available else ()
    patient = PatientContext(
        age_years=age_years(p, as_of) if p else None,
        sex=sex(p) if p else Sex.UNKNOWN,
        allergy_history=allergy_history,
        allergies=allergies,
        conditions=map_conditions(res.get("Condition", [])),
        observations=map_observations(res.get("Observation", [])),
        history_available=fetched.history_available,
        labs_available="Observation" not in missing,
        conditions_available="Condition" not in missing,
        pregnant=pregnancy_status(res.get("Observation", []), as_of) if "Observation" not in missing else None,
    )
    return AssembledContext(patient, history, facility_of(p) if p else None, fetched.warnings)
