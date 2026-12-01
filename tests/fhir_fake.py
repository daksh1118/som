"""In-process fake FHIR R4 server (httpx MockTransport) with a synthetic patient record.

SYNTHETIC — NOT FOR CLINICAL USE. Patient/p1: male, born 1956-05-01 (70 at the default
as_of). Records chosen to exercise each reconciliation label:

* warfarin: active MedicationRequest (10 d ago)            → confirmed_active (prescribed)
* metformin: dispense 20 d ago, 30 d supply                 → confirmed_active (dispensed)
* omeprazole: dispense 200 d ago, 30 d supply               → historical
* paracetamol: patient-reported MedicationStatement active  → likely_active (reported)
* amoxicillin: completed MedicationRequest                  → historical
* aspirin: request on-hold                                  → unknown
Allergy: amoxicillin (SNOMED placeholder SYN-SUB-0008), confirmed.
Labs: creatinine 2.4 mg/dL (10 d ago), weight 60 kg.
CareTeam: Practitioner/doc-1.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any

import httpx

AS_OF = dt.datetime(2026, 11, 28, 9, 0, tzinfo=dt.UTC)
SNOMED = "http://snomed.info/sct"


def _days_ago(n: int) -> str:
    return (AS_OF - dt.timedelta(days=n)).isoformat()


def _med(code: str, text: str) -> dict[str, Any]:
    return {"coding": [{"system": SNOMED, "code": code, "display": text}], "text": text}


def _dosage(dose: int, freq: int, unit: str = "{tablet}") -> list[dict[str, Any]]:
    return [{"timing": {"repeat": {"frequency": freq, "period": 1, "periodUnit": "d"}},
             "route": {"coding": [{"system": SNOMED, "code": "26643006"}]},
             "doseAndRate": [{"doseQuantity": {"value": dose, "unit": unit, "system": "http://unitsofmeasure.org",
                                               "code": unit}}]}]


def patient_record() -> dict[str, list[dict[str, Any]]]:
    """Resources by type for Patient/p1."""
    pref = {"reference": "Patient/p1"}
    return {
        "Patient": [{"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1956-05-01",
                     "managingOrganization": {"reference": "Organization/f1"}}],
        "MedicationRequest": [
            {"resourceType": "MedicationRequest", "id": "rx-warf", "status": "active", "intent": "order",
             "subject": pref, "authoredOn": _days_ago(10), "medicationCodeableConcept": _med("SYN-PRD-0007", "Synfarin 5"),
             "dosageInstruction": _dosage(1, 1)},
            {"resourceType": "MedicationRequest", "id": "rx-amox", "status": "completed", "intent": "order",
             "subject": pref, "authoredOn": _days_ago(60), "medicationReference": {"reference": "Medication/amox"},
             "dosageInstruction": _dosage(1, 3)},
            {"resourceType": "MedicationRequest", "id": "rx-asp", "status": "on-hold", "intent": "order",
             "subject": pref, "authoredOn": _days_ago(30), "contained": [
                 {"resourceType": "Medication", "id": "m1", "code": _med("SYN-PRD-0008", "Synaspirin 75")}],
             "medicationReference": {"reference": "#m1"}},
            {"resourceType": "MedicationRequest", "id": "rx-err", "status": "entered-in-error", "intent": "order",
             "subject": pref, "medicationCodeableConcept": _med("SYN-PRD-0016", "Synvastin 20")},
        ],
        "Medication": [{"resourceType": "Medication", "id": "amox", "code": _med("SYN-PRD-0009", "Synamox 500")}],
        "MedicationDispense": [
            {"resourceType": "MedicationDispense", "id": "md-met", "status": "completed", "subject": pref,
             "whenHandedOver": _days_ago(20), "daysSupply": {"value": 30, "unit": "d", "code": "d",
                                                             "system": "http://unitsofmeasure.org"},
             "medicationCodeableConcept": _med("SYN-PRD-0012", "Synformin 500"), "dosageInstruction": _dosage(1, 2)},
            {"resourceType": "MedicationDispense", "id": "md-ome", "status": "completed", "subject": pref,
             "whenHandedOver": _days_ago(200), "daysSupply": {"value": 30, "unit": "d", "code": "d",
                                                              "system": "http://unitsofmeasure.org"},
             "medicationCodeableConcept": _med("SYN-PRD-0005", "Synprazole 20")},
        ],
        "MedicationStatement": [
            {"resourceType": "MedicationStatement", "id": "ms-para", "status": "active", "subject": pref,
             "effectiveDateTime": _days_ago(5), "medicationCodeableConcept": {"text": "Synthamol 500"},
             "dosage": _dosage(1, 3)},
        ],
        "AllergyIntolerance": [
            {"resourceType": "AllergyIntolerance", "id": "al-amox", "patient": pref, "criticality": "high",
             "clinicalStatus": {"coding": [{"code": "active"}]}, "verificationStatus": {"coding": [{"code": "confirmed"}]},
             "code": {"coding": [{"system": SNOMED, "code": "SYN-SUB-0008", "display": "amoxicillin"}]}},
        ],
        "Condition": [{"resourceType": "Condition", "id": "c1", "subject": pref,
                       "clinicalStatus": {"coding": [{"code": "active"}]},
                       "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10", "code": "E11"}]}}],
        "Observation": [
            {"resourceType": "Observation", "id": "o-cr", "status": "final", "subject": pref,
             "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]},
             "effectiveDateTime": _days_ago(10),
             "valueQuantity": {"value": 2.4, "unit": "mg/dL", "system": "http://unitsofmeasure.org", "code": "mg/dL"}},
            {"resourceType": "Observation", "id": "o-wt", "status": "final", "subject": pref,
             "code": {"coding": [{"system": "http://loinc.org", "code": "29463-7"}]},
             "effectiveDateTime": _days_ago(10),
             "valueQuantity": {"value": 60, "unit": "kg", "system": "http://unitsofmeasure.org", "code": "kg"}},
        ],
        "CareTeam": [{"resourceType": "CareTeam", "id": "ct1", "status": "active", "subject": pref,
                      "participant": [{"member": {"reference": "Practitioner/doc-1"}}]}],
    }


class FakeFHIR:
    """Routes ``GET [base]/Type`` searches and ``GET [base]/Type/id`` reads to an in-memory record."""

    def __init__(self, record: dict[str, list[dict[str, Any]]] | None = None, page_size: int = 2) -> None:
        self.record = record if record is not None else patient_record()
        self.page_size = page_size
        self.fail: dict[str, Callable[[], httpx.Response]] = {}
        self.calls: list[str] = []
        self.posted: list[dict[str, Any]] = []
        self.batches = 0
        #: Set to e.g. 405 to simulate a server that does not support batch.
        self.batch_status: int | None = None

    def fail_with(self, resource_type: str, status: int = 500) -> None:
        """Make every request for ``resource_type`` return ``status``."""
        self.fail[resource_type] = lambda: httpx.Response(status, json={"resourceType": "OperationOutcome"})

    def timeout_on(self, resource_type: str) -> None:
        """Make requests for ``resource_type`` raise a timeout."""
        def boom() -> httpx.Response:
            raise httpx.ReadTimeout("timeout")
        self.fail[resource_type] = boom

    def _batch(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        """FHIR ``batch``: each GET answered independently (a per-type failure fails only its entry)."""
        self.batches += 1
        if self.batch_status is not None:
            return httpx.Response(self.batch_status, json={"resourceType": "OperationOutcome"})
        base = str(request.url).rstrip("/")
        entries = []
        for e in body.get("entry", []):
            sub = self.handle(httpx.Request("GET", f"{base}/{e['request']['url']}"))
            entry: dict[str, Any] = {"response": {"status": f"{sub.status_code} {sub.reason_phrase}"}}
            if sub.status_code < 300:
                entry["resource"] = sub.json()
            entries.append(entry)
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "batch-response", "entry": entries})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/fhir/", 1)[-1].strip("/")
        self.calls.append(path)
        if request.method == "POST":
            body = json.loads(request.content)
            if body.get("type") == "batch":
                return self._batch(request, body)
            self.posted.append(body)
            return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response"})
        rtype, _, rid = path.partition("/")
        if rtype in self.fail:
            return self.fail[rtype]()
        if rtype == "metadata":
            return httpx.Response(200, json={"resourceType": "CapabilityStatement"})
        items = self.record.get(rtype, [])
        if rid:
            hit = next((r for r in items if r.get("id") == rid), None)
            return httpx.Response(200, json=hit) if hit else httpx.Response(404, json={"resourceType": "OperationOutcome"})
        offset = int(request.url.params.get("_offset", "0"))
        page = items[offset: offset + self.page_size]
        entries = [{"resource": r, "search": {"mode": "match"}} for r in page]
        if "_include" in request.url.params and rtype == "MedicationRequest" and offset == 0:
            entries += [{"resource": m, "search": {"mode": "include"}} for m in self.record.get("Medication", [])]
        links = []
        if offset + self.page_size < len(items):
            nxt = request.url.copy_merge_params({"_offset": str(offset + self.page_size)})
            links.append({"relation": "next", "url": str(nxt)})
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "searchset", "entry": entries, "link": links})
