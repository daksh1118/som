"""Contract tests: FHIR R4 resources we emit carry every element R4 marks as required (1..*),
use valid value-set codes for the coded elements we set, and contain no free text beyond the summary."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal as D

import pytest

from knowledge_base.memory import InMemoryKB
from services.agent_api.fhir_out import check_bundle, detected_issue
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
    PatientContext,
    Timing,
)
from services.rule_engine.policy import load_policy
from services.rule_engine.results import EngineResult

AT = dt.datetime(2026, 11, 28, 9, tzinfo=dt.UTC)
RUN = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture(scope="module")
def result(kb: InMemoryKB) -> EngineResult:
    norm = Normaliser(kb)

    def entry(i: str, text: str, label: ActivityLabel) -> MedicationEntry:
        r = norm.resolve(text)
        return MedicationEntry(entry_id=i, display=text, activity=label, resolution=r.status, product_id=r.product_id,
                               components=r.components, dosage=DoseInstruction(
                                   dose=Quantity(value=D(1), unit="{tablet}"), timing=Timing(frequency=1, period=D(1))))

    inp = EngineInput(as_of=AT, medications=(
        entry("MedicationRequest/rx-1", "Synfarin 5", ActivityLabel.CONFIRMED_ACTIVE),
        entry("draft:d1", "Synaspirin 75", ActivityLabel.DRAFT),
        entry("draft:d2", "Synamox 500", ActivityLabel.DRAFT),
    ), patient=PatientContext(allergy_history=AllergyHistory.AVAILABLE,
                              allergies=(Allergy(record_id="AllergyIntolerance/a", ingredient_id="ing.amoxicillin"),)))
    return evaluate(inp, kb, load_policy())


def test_detected_issue_required_elements(result: EngineResult) -> None:
    for f in result.findings:
        di = detected_issue(f, "Patient/p1", AT, result)
        assert di["resourceType"] == "DetectedIssue"
        assert di["status"] in {"registered", "preliminary", "final", "amended"}  # 1..1 required
        assert di["severity"] in {"high", "moderate", "low"}
        assert di["patient"]["reference"] == "Patient/p1"
        assert len(di["detail"]) <= 140
        for imp in di["implicated"]:
            assert "reference" not in imp or imp["reference"].startswith("MedicationRequest/")  # drafts aren't refs
        assert {"system": "https://som.health/fhir/CodeSystem/finding-kind", "code": f.kind} in di["code"]["coding"]


def test_v3_codes_only_for_mapped_checks(result: EngineResult) -> None:
    codes = {f.check_code.value: detected_issue(f, "Patient/p1", AT, result)["code"]["coding"] for f in result.findings}
    assert {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "DRG"} in codes["C02"]
    assert {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "ALGY"} in codes["C03"]


def test_transaction_bundle_contract(result: EngineResult) -> None:
    bundle = check_bundle(RUN, "t1", "Patient/p1", "u-doc", AT, result)
    assert bundle["type"] == "transaction"
    full_urls = [e["fullUrl"] for e in bundle["entry"]]
    assert len(set(full_urls)) == len(full_urls)
    for e in bundle["entry"]:
        assert e["fullUrl"].startswith("urn:uuid:")
        assert e["request"]["method"] == "POST"
        assert e["request"]["url"] == e["resource"]["resourceType"]
    by_type: dict[str, list[dict[str, object]]] = {}
    for e in bundle["entry"]:
        by_type.setdefault(e["resource"]["resourceType"], []).append(e["resource"])
    (prov,) = by_type["Provenance"]
    assert prov["target"] and prov["recorded"] and prov["agent"]           # R4 1..* / 1..1
    targets = {t["reference"] for t in prov["target"]}  # type: ignore[attr-defined]
    issue_urls = {e["fullUrl"] for e in bundle["entry"] if e["resource"]["resourceType"] == "DetectedIssue"}
    assert targets == issue_urls
    (audit,) = by_type["AuditEvent"]
    assert audit["type"] and audit["recorded"] and audit["agent"] and audit["source"]["observer"]  # type: ignore[index]
    assert audit["action"] in {"C", "R", "U", "D", "E"}
    assert audit["outcome"] in {"0", "4", "8", "12"}


def test_bundle_is_deterministic(result: EngineResult) -> None:
    assert check_bundle(RUN, "t1", "Patient/p1", "u", AT, result) == check_bundle(RUN, "t1", "Patient/p1", "u", AT, result)


def test_no_findings_bundle_has_only_audit(kb: InMemoryKB) -> None:
    empty = evaluate(EngineInput(as_of=AT, medications=(), patient=PatientContext()), kb, load_policy())
    bundle = check_bundle(RUN, "t1", "Patient/p1", "u", AT, empty)
    assert [e["resource"]["resourceType"] for e in bundle["entry"]] == ["AuditEvent"]
