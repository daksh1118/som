"""Synthetic load-test population (SYNTHETIC — NOT FOR CLINICAL USE).

A reproducible population of patients with varied medication histories drawn from the
synthetic KB's products, so every request exercises the full check path (normalisation,
reconciliation, all 14 checks) with realistic list sizes.

Specification: "Synthetic patients from Synthea (FHIR R4) for integration and load tests".
Synthea codes medicines in RxNorm. The synthetic KB uses placeholder SNOMED/SYN codes, so
Synthea bundles would normalise to "unrecognised" and skip most of the engine. TODO(decision):
once a licensed KB with an RxNorm (or India Drug Extension) crosswalk is chosen, load Synthea
bundles here instead; the generator's shape (Patient, MedicationRequest/Dispense/Statement,
Condition, Observation, AllergyIntolerance, CareTeam) is the same.
"""

from __future__ import annotations

import datetime as dt
import random
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
PRODUCTS = REPO / "knowledge_base" / "fixtures" / "synthetic_v1" / "products.yaml"
SNOMED = "http://snomed.info/sct"
UCUM = "http://unitsofmeasure.org"
ICD10 = "http://hl7.org/fhir/sid/icd-10"
CONDITIONS = (("E11", ICD10), ("I10", ICD10), ("K25", ICD10), ("N18.3", ICD10), ("22298006", SNOMED))

Resource = dict[str, Any]


def products() -> list[tuple[str, str]]:
    """(snomed_product_id, brand_name) of every synthetic product."""
    rows = yaml.safe_load(PRODUCTS.read_text(encoding="utf-8"))
    return [(str(r["snomed_product_id"]), str(r["brand_name"])) for r in rows]


def _med(code: str, text: str) -> Resource:
    return {"coding": [{"system": SNOMED, "code": code, "display": text}], "text": text}


def _dosage(freq: int) -> list[Resource]:
    return [
        {
            "timing": {"repeat": {"frequency": freq, "period": 1, "periodUnit": "d"}},
            "doseAndRate": [{"doseQuantity": {"value": 1, "unit": "{tablet}", "system": UCUM, "code": "{tablet}"}}],
        }
    ]


def patient(i: int, now: dt.datetime, rng: random.Random, catalogue: list[tuple[str, str]]) -> dict[str, list[Resource]]:
    """All resources for synthetic patient ``p{i}``."""
    pid = f"p{i}"
    ref = {"reference": f"Patient/{pid}"}
    age = rng.randint(25, 92)
    born = (now - dt.timedelta(days=365 * age + rng.randint(0, 364))).date().isoformat()

    def ago(days: int) -> str:
        return (now - dt.timedelta(days=days)).isoformat()

    n_meds = rng.choice((3, 5, 8, 10, 12, 15, 20))
    meds = rng.sample(catalogue, k=min(n_meds, len(catalogue)))
    requests, dispenses, statements = [], [], []
    for j, (code, name) in enumerate(meds):
        kind = j % 3
        if kind == 0:
            requests.append({
                "resourceType": "MedicationRequest", "id": f"{pid}-rx{j}", "status": "active", "intent": "order",
                "subject": ref, "authoredOn": ago(rng.randint(1, 90)), "medicationCodeableConcept": _med(code, name),
                "dosageInstruction": _dosage(rng.choice((1, 2, 3))),
            })
        elif kind == 1:
            dispenses.append({
                "resourceType": "MedicationDispense", "id": f"{pid}-md{j}", "status": "completed", "subject": ref,
                "whenHandedOver": ago(rng.randint(1, 120)),
                "daysSupply": {"value": 30, "unit": "d", "code": "d", "system": UCUM},
                "medicationCodeableConcept": _med(code, name), "dosageInstruction": _dosage(rng.choice((1, 2))),
            })
        else:
            statements.append({
                "resourceType": "MedicationStatement", "id": f"{pid}-ms{j}", "status": "active", "subject": ref,
                "effectiveDateTime": ago(rng.randint(1, 30)), "medicationCodeableConcept": {"text": name},
                "dosage": _dosage(1),
            })
    conditions = [
        {
            "resourceType": "Condition", "id": f"{pid}-c{k}", "subject": ref,
            "clinicalStatus": {"coding": [{"code": "active"}]}, "code": {"coding": [{"system": sys, "code": c}]},
        }
        for k, (c, sys) in enumerate(rng.sample(CONDITIONS, k=rng.randint(0, 3)))
    ]
    labs = [
        ("2160-0", round(rng.uniform(0.6, 3.5), 2), "mg/dL"),
        ("29463-7", rng.randint(40, 110), "kg"),
    ]
    observations = [
        {
            "resourceType": "Observation", "id": f"{pid}-o{k}", "status": "final", "subject": ref,
            "code": {"coding": [{"system": "http://loinc.org", "code": loinc}]}, "effectiveDateTime": ago(10),
            "valueQuantity": {"value": v, "unit": u, "system": UCUM, "code": u},
        }
        for k, (loinc, v, u) in enumerate(labs)
    ]
    return {
        "Patient": [{"resourceType": "Patient", "id": pid, "gender": rng.choice(("male", "female")),
                     "birthDate": born, "managingOrganization": {"reference": "Organization/f1"}}],
        "MedicationRequest": requests,
        "MedicationDispense": dispenses,
        "MedicationStatement": statements,
        "AllergyIntolerance": [],
        "Condition": conditions,
        "Observation": observations,
        "CareTeam": [{"resourceType": "CareTeam", "id": f"{pid}-ct", "status": "active", "subject": ref,
                      "participant": [{"member": {"reference": "Practitioner/doc-1"}}]}],
    }


def population(n: int, seed: int = 20261130, now: dt.datetime | None = None) -> dict[str, dict[str, list[Resource]]]:
    """``n`` patients keyed by id (deterministic for a given seed and date)."""
    rng = random.Random(seed)  # noqa: S311 (synthetic data, not security)
    at = now or dt.datetime.now(dt.UTC)
    catalogue = products()
    return {f"p{i}": patient(i, at, rng, catalogue) for i in range(n)}


def draft_panels() -> list[list[Resource]]:
    """Draft-order panels the load test cycles through (1–3 new orders per check)."""
    names = [name for _, name in products()]
    panels: list[list[Resource]] = []
    for k in range(len(names)):
        chosen = [names[(k + j * 7) % len(names)] for j in range(1 + k % 3)]
        panels.append([
            {"id": f"d{j}", "text": t, "dose": {"value": 1, "unit": "{tablet}"},
             "timing": {"frequency": 1, "period": 1, "period_unit": "d"}}
            for j, t in enumerate(chosen)
        ])
    return panels
