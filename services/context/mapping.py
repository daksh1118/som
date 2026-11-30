"""FHIR R4 resources → rule-engine inputs (pure functions, tolerant parsing).

Unexpected or missing elements never raise. They produce ``None`` / unmapped values,
which the checks report as missing data. Free text from FHIR is data only: it goes to
the normaliser and is never interpreted as instructions.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from knowledge_base.memory import InMemoryKB
from services.normalizer.models import ResolutionMethod
from services.normalizer.normaliser import Normaliser
from services.normalizer.routes import route_from
from services.normalizer.units import Quantity, canonical_unit, days_exact
from services.rule_engine.inputs import (
    Allergy,
    AllergyCriticality,
    AllergyHistory,
    AllergyVerification,
    Condition,
    DoseInstruction,
    Observation,
    Sex,
    Timing,
)

Resource = dict[str, Any]

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"
#: Allergy-class codes of the KB (``kb.allergy_class.allergy_class_code``).
KB_ALLERGY_CLASS_SYSTEM = "https://som.health/fhir/CodeSystem/kb-allergy-class"
#: SNOMED CT 716186003 |No known allergy (situation)|. TODO(terminology-review).
NO_KNOWN_ALLERGY = {"716186003"}
#: LOINC 82810-3 Pregnancy status; SNOMED 77386006 |Pregnant|, 60001007 |Not pregnant|. TODO(terminology-review).
PREGNANCY_STATUS_LOINC = "82810-3"
PREGNANT = {"77386006"}
NOT_PREGNANT = {"60001007"}


# ------------------------------------------------------------------ primitives


def parse_datetime(value: object) -> dt.datetime | None:
    """FHIR date/dateTime/instant → aware datetime (UTC assumed when no offset; dates → 00:00Z)."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    try:
        if len(text) == 4:
            return dt.datetime(int(text), 1, 1, tzinfo=dt.UTC)
        if len(text) == 7:
            return dt.datetime(int(text[:4]), int(text[5:7]), 1, tzinfo=dt.UTC)
        if len(text) == 10:
            return dt.datetime.fromisoformat(text).replace(tzinfo=dt.UTC)
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def _dec(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def codings(concept: object) -> list[dict[str, Any]]:
    """``CodeableConcept.coding`` as a list of dicts (empty if absent)."""
    if not isinstance(concept, dict):
        return []
    return [c for c in concept.get("coding", []) or [] if isinstance(c, dict)]


def first_code(concept: object, system: str) -> str | None:
    """First code from ``system`` in a CodeableConcept."""
    return next((str(c["code"]) for c in codings(concept) if c.get("system") == system and c.get("code")), None)


def concept_text(concept: object) -> str | None:
    """``text`` or first ``display`` of a CodeableConcept."""
    if not isinstance(concept, dict):
        return None
    if concept.get("text"):
        return str(concept["text"])
    return next((str(c["display"]) for c in codings(concept) if c.get("display")), None)


def status_code(concept: object) -> str | None:
    """First code of a status CodeableConcept (clinicalStatus / verificationStatus)."""
    return next((str(c["code"]) for c in codings(concept) if c.get("code")), None)


def quantity(q: object) -> Quantity | None:
    """FHIR Quantity → UCUM Quantity (prefers ``code`` when system is UCUM, else ``unit``)."""
    if not isinstance(q, dict):
        return None
    value = _dec(q.get("value"))
    unit = q.get("code") if q.get("system") == UCUM and q.get("code") else q.get("unit")
    if value is None or not unit:
        return None
    return Quantity(value=value, unit=canonical_unit(str(unit)))


# ------------------------------------------------------------------ patient


def age_years(patient: Resource, as_of: dt.datetime) -> Decimal | None:
    """Completed years at ``as_of`` from ``birthDate`` (partial dates: first day of the period)."""
    born = parse_datetime(patient.get("birthDate"))
    if born is None or born > as_of:
        return None
    years = as_of.year - born.year - ((as_of.month, as_of.day) < (born.month, born.day))
    return Decimal(years)


def sex(patient: Resource) -> Sex:
    """Administrative gender."""
    try:
        return Sex(str(patient.get("gender", "unknown")))
    except ValueError:
        return Sex.UNKNOWN


def facility_of(patient: Resource) -> str | None:
    """``managingOrganization`` reference (used as the facility attribute for ABAC)."""
    org = patient.get("managingOrganization")
    return str(org["reference"]) if isinstance(org, dict) and org.get("reference") else None


# ------------------------------------------------------------------ allergies


def map_allergies(
    resources: list[Resource], kb: InMemoryKB, normaliser: Normaliser
) -> tuple[AllergyHistory, tuple[Allergy, ...]]:
    """AllergyIntolerance[] → (history state, mapped allergies).

    Mapping order: SNOMED substance → KB ingredient; KB allergy-class code; exact KB
    ingredient name or synonym (never fuzzy, so a wrong allergen is never guessed).
    A lone active "no known allergy" record → ``NO_KNOWN_ALLERGIES``.
    """
    allergies: list[Allergy] = []
    nka = False
    for r in resources:
        code = r.get("code")
        verification = status_code(r.get("verificationStatus")) or "unconfirmed"
        clinical = status_code(r.get("clinicalStatus")) or "active"
        if first_code(code, SNOMED) in NO_KNOWN_ALLERGY:
            nka = nka or (clinical == "active" and verification not in ("refuted", "entered-in-error"))
            continue
        snomed = first_code(code, SNOMED)
        hit = kb.ingredients_by_snomed.get(snomed) if snomed else None
        ingredient = hit.id if hit else None
        klass = first_code(code, KB_ALLERGY_CLASS_SYSTEM)
        text = concept_text(code)
        if ingredient is None and klass is None and text:
            res = normaliser.resolve(text=text)
            if res.method is ResolutionMethod.INGREDIENT_EXACT and len(res.components) == 1:
                ingredient = res.components[0].ingredient_id
        try:
            ver = AllergyVerification(verification)
        except ValueError:
            ver = AllergyVerification.UNCONFIRMED
        crit = r.get("criticality")
        allergies.append(
            Allergy(
                record_id=f"AllergyIntolerance/{r.get('id')}",
                ingredient_id=ingredient,
                allergy_class_code=klass if klass in kb.ingredients_by_allergy_class else None,
                display=text or "",
                clinical_status=clinical,
                verification=ver,
                criticality=AllergyCriticality(crit) if crit in {c.value for c in AllergyCriticality} else None,
            )
        )
    if not allergies and nka:
        return AllergyHistory.NO_KNOWN_ALLERGIES, ()
    return AllergyHistory.AVAILABLE, tuple(allergies)


# ------------------------------------------------------------------ observations / conditions


def map_observations(resources: list[Resource]) -> tuple[Observation, ...]:
    """Observation[] → LOINC-coded quantities (one per LOINC coding; components ignored)."""
    out: list[Observation] = []
    for r in resources:
        value = quantity(r.get("valueQuantity"))
        when = (
            parse_datetime(r.get("effectiveDateTime"))
            or parse_datetime((r.get("effectivePeriod") or {}).get("start"))
            or parse_datetime(r.get("issued"))
        )
        if value is None or when is None:
            continue
        out.extend(
            Observation(code=str(c["code"]), value=value, effective=when, status=str(r.get("status", "unknown")))
            for c in codings(r.get("code"))
            if c.get("system") == LOINC and c.get("code")
        )
    return tuple(out)


def pregnancy_status(resources: list[Resource], as_of: dt.datetime) -> bool | None:
    """Latest coded pregnancy-status Observation → True / False, or None if absent/uncoded."""
    latest: tuple[dt.datetime, bool] | None = None
    for r in resources:
        if first_code(r.get("code"), LOINC) != PREGNANCY_STATUS_LOINC or r.get("status") not in ("final", "amended"):
            continue
        when = parse_datetime(r.get("effectiveDateTime")) or parse_datetime(r.get("issued"))
        code = first_code(r.get("valueCodeableConcept"), SNOMED)
        if when is None or when > as_of or code not in PREGNANT | NOT_PREGNANT:
            continue
        if latest is None or when > latest[0]:
            latest = (when, code in PREGNANT)
    return latest[1] if latest else None


def map_conditions(resources: list[Resource]) -> tuple[Condition, ...]:
    """Condition[] → (system, code) pairs."""
    return tuple(
        Condition(
            system=str(c["system"]),
            code=str(c["code"]),
            clinical_status=status_code(r.get("clinicalStatus")) or "active",
        )
        for r in resources
        for c in codings(r.get("code"))
        if c.get("system") and c.get("code")
    )


# ------------------------------------------------------------------ medication records


class MedRecord(BaseModel):
    """One MedicationRequest / MedicationDispense / MedicationStatement, flattened for S5."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Literal["request", "dispense", "statement"]
    reference: str
    status: str
    code: str | None = None
    text: str | None = None
    date: dt.datetime | None = None
    validity_end: dt.datetime | None = None
    days_supply: Decimal | None = None
    dosage: DoseInstruction = DoseInstruction()
    route: str | None = None


def _medication(r: Resource, included: dict[str, Resource]) -> tuple[str | None, str | None]:
    """(SNOMED code, text) from medicationCodeableConcept or a contained/included Medication."""
    concept = r.get("medicationCodeableConcept")
    ref = (r.get("medicationReference") or {}).get("reference")
    if concept is None and isinstance(ref, str):
        if ref.startswith("#"):
            med = next((c for c in r.get("contained", []) or [] if f"#{c.get('id')}" == ref), None)
        else:
            med = included.get(ref)
        concept = (med or {}).get("code")
        if concept is None and (r.get("medicationReference") or {}).get("display"):
            return None, str(r["medicationReference"]["display"])
    return first_code(concept, SNOMED), concept_text(concept)


def map_dosage(instr: object) -> tuple[DoseInstruction, str | None]:
    """First Dosage → (DoseInstruction, route)."""
    if not isinstance(instr, list) or not instr or not isinstance(instr[0], dict):
        return DoseInstruction(), None
    d = instr[0]
    dose = None
    for dr in d.get("doseAndRate", []) or []:
        dose = quantity(dr.get("doseQuantity")) if isinstance(dr, dict) else None
        if dose is not None:
            break
    repeat = ((d.get("timing") or {}).get("repeat")) or {}
    timing = None
    freq, period = repeat.get("frequency"), _dec(repeat.get("period"))
    if isinstance(freq, int) and freq > 0 and period is not None and period > 0:
        timing = Timing(frequency=freq, period=period, period_unit=str(repeat.get("periodUnit", "d")))
    as_needed = bool(d.get("asNeededBoolean")) or "asNeededCodeableConcept" in d
    max_admin = None
    mdpp = d.get("maxDosePerPeriod")
    if isinstance(mdpp, dict) and dose is not None:
        num, den = quantity(mdpp.get("numerator")), quantity(mdpp.get("denominator"))
        if num is not None and den is not None and num.unit == dose.unit and dose.value > 0:
            try:
                days = days_exact(den)
                max_admin = (num.value / dose.value) / (Decimal(days.numerator) / Decimal(days.denominator))
            except ValueError:
                max_admin = None
    route_concept = d.get("route")
    route = route_from(first_code(route_concept, SNOMED), concept_text(route_concept))
    return DoseInstruction(
        dose=dose,
        timing=timing,
        as_needed=as_needed,
        max_administrations_per_day=max_admin if max_admin and max_admin > 0 else None,
    ), route


def map_requests(resources: list[Resource], included: dict[str, Resource]) -> list[MedRecord]:
    """MedicationRequest[] → records (entered-in-error dropped)."""
    out = []
    for r in resources:
        if r.get("status") == "entered-in-error":
            continue
        code, text = _medication(r, included)
        dosage, route = map_dosage(r.get("dosageInstruction"))
        validity = ((r.get("dispenseRequest") or {}).get("validityPeriod")) or {}
        out.append(
            MedRecord(
                source="request",
                reference=f"MedicationRequest/{r.get('id')}",
                status=str(r.get("status", "unknown")),
                code=code,
                text=text,
                date=parse_datetime(r.get("authoredOn")),
                validity_end=parse_datetime(validity.get("end")),
                dosage=dosage,
                route=route,
            )
        )
    return out


def map_dispenses(resources: list[Resource], included: dict[str, Resource]) -> list[MedRecord]:
    """MedicationDispense[] → records (``daysSupply`` must be in days to count)."""
    out = []
    for r in resources:
        if r.get("status") == "entered-in-error":
            continue
        code, text = _medication(r, included)
        dosage, route = map_dosage(r.get("dosageInstruction"))
        supply = quantity(r.get("daysSupply"))
        days = None
        if supply is not None:
            try:
                f = days_exact(supply)
                days = Decimal(f.numerator) / Decimal(f.denominator)
            except ValueError:
                days = None
        out.append(
            MedRecord(
                source="dispense",
                reference=f"MedicationDispense/{r.get('id')}",
                status=str(r.get("status", "unknown")),
                code=code,
                text=text,
                date=parse_datetime(r.get("whenHandedOver")),
                days_supply=days,
                dosage=dosage,
                route=route,
            )
        )
    return out


def map_statements(resources: list[Resource], included: dict[str, Resource]) -> list[MedRecord]:
    """MedicationStatement[] (patient-reported) → records."""
    out = []
    for r in resources:
        if r.get("status") == "entered-in-error":
            continue
        code, text = _medication(r, included)
        dosage, route = map_dosage(r.get("dosage"))
        when = (
            parse_datetime(r.get("effectiveDateTime"))
            or parse_datetime((r.get("effectivePeriod") or {}).get("start"))
            or parse_datetime(r.get("dateAsserted"))
        )
        out.append(
            MedRecord(
                source="statement",
                reference=f"MedicationStatement/{r.get('id')}",
                status=str(r.get("status", "unknown")),
                code=code,
                text=text,
                date=when,
                dosage=dosage,
                route=route,
            )
        )
    return out
