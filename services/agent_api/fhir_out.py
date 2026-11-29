"""FHIR R4 resources written back after a check (S9): DetectedIssue per finding, AuditEvent, Provenance.

They are queued as one ``transaction`` Bundle in ``app.fhir_outbox`` inside the same
database transaction as the check run, so the record and the queue can't diverge. FHIR
writes never sit on the synchronous path. :func:`send_pending` delivers them (event
worker / background task).

Code systems:
* DetectedIssue.code: ``https://som.health/fhir/CodeSystem/finding-kind`` (our own kinds),
  plus HL7 v3 ActCode for the three alert types we map with confidence (DRG, DUPTHPY,
  ALGY). TODO(terminology-review): confirm the v3 mappings and add dose/renal codes.
* AuditEvent.type: ``rest`` (audit-event-type).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from knowledge_base.domain import Severity
from services.agent_api.db_models import FhirOutboxRow
from services.common.logs import get_logger
from services.context.fhir_client import FHIRClient
from services.rule_engine.results import EngineResult, Finding
from services.rule_engine.version import ENGINE_VERSION

log = get_logger(__name__)

KIND_SYSTEM = "https://som.health/fhir/CodeSystem/finding-kind"
V3_ACT = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
V3_BY_CHECK = {"C02": "DRG", "C01": "DUPTHPY", "C03": "ALGY"}
DETECTED_SEVERITY = {
    Severity.CONTRAINDICATED: "high",
    Severity.MAJOR: "high",
    Severity.MODERATE: "moderate",
    Severity.MINOR: "low",
}
RULE_EXT = "https://som.health/fhir/StructureDefinition/rule-ref"
KB_EXT = "https://som.health/fhir/StructureDefinition/kb-release"


def _is_fhir_ref(ref: str) -> bool:
    head, _, tail = ref.partition("/")
    return bool(tail) and head[:1].isupper() and head.isalpha()


def detected_issue(f: Finding, patient_ref: str, at: dt.datetime, result: EngineResult) -> dict[str, Any]:
    """DetectedIssue for one finding (status preliminary until a clinician acts, Phase 4)."""
    coding = [{"system": KIND_SYSTEM, "code": f.kind}]
    if f.check_code.value in V3_BY_CHECK:
        coding.append({"system": V3_ACT, "code": V3_BY_CHECK[f.check_code.value]})
    return {
        "resourceType": "DetectedIssue",
        "status": "preliminary",
        "code": {"coding": coding, "text": f.kind},
        "severity": DETECTED_SEVERITY[f.severity],
        "patient": {"reference": patient_ref},
        "identifiedDateTime": at.isoformat(),
        "implicated": [
            {"reference": m.entry_id, "display": m.display} if _is_fhir_ref(m.entry_id) else {"display": m.display}
            for m in f.medicines
        ],
        "detail": f.summary,
        "reference": f.source_ref,
        "identifier": [{"system": "https://som.health/fhir/finding-id", "value": f.id}],
        "extension": [
            {"url": RULE_EXT, "valueString": f.rule_ref},
            {"url": KB_EXT, "valueString": f"{result.kb_version} ({result.kb_checksum[:12]})"},
        ],
    }


def check_bundle(
    check_run_id: uuid.UUID, tenant_id: str, patient_ref: str, user_id: str, at: dt.datetime, result: EngineResult
) -> dict[str, Any]:
    """Transaction Bundle: DetectedIssue × n, Provenance (targets them), AuditEvent."""
    entries: list[dict[str, Any]] = []
    targets = []
    for f in result.findings:
        full = f"urn:uuid:{uuid.uuid5(check_run_id, f.id)}"
        targets.append({"reference": full})
        entries.append(
            {
                "fullUrl": full,
                "resource": detected_issue(f, patient_ref, at, result),
                "request": {"method": "POST", "url": "DetectedIssue"},
            }
        )
    device = {"display": f"SOM Polypharmacy Safety Agent rule engine {ENGINE_VERSION}"}
    if targets:
        entries.append(
            {
                "fullUrl": f"urn:uuid:{uuid.uuid5(check_run_id, 'provenance')}",
                "resource": {
                    "resourceType": "Provenance",
                    "target": targets,
                    "recorded": at.isoformat(),
                    "agent": [
                        {"who": device},
                        {"who": {"reference": f"Practitioner/{user_id}"}, "role": [{"text": "requester"}]},
                    ],
                    "entity": [
                        {
                            "role": "source",
                            "what": {
                                "display": (
                                    f"KB {result.kb_version} {result.kb_checksum}; policy {result.policy_version} "
                                    f"{result.policy_checksum[:12]}; input {result.input_hash}"
                                )
                            },
                        }
                    ],
                },
                "request": {"method": "POST", "url": "Provenance"},
            }
        )
    entries.append(
        {
            "fullUrl": f"urn:uuid:{uuid.uuid5(check_run_id, 'audit')}",
            "resource": {
                "resourceType": "AuditEvent",
                "type": {"system": "http://terminology.hl7.org/CodeSystem/audit-event-type", "code": "rest"},
                "action": "E",
                "recorded": at.isoformat(),
                "outcome": "0",
                "agent": [{"who": {"reference": f"Practitioner/{user_id}"}, "requestor": True}],
                "source": {"observer": device},
                "entity": [
                    {"what": {"reference": patient_ref}},
                    {
                        "what": {
                            "identifier": {"system": "https://som.health/fhir/check-run", "value": str(check_run_id)}
                        }
                    },
                ],
            },
            "request": {"method": "POST", "url": "AuditEvent"},
        }
    )
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": entries,
        "meta": {"tag": [{"system": "https://som.health/fhir/tenant", "code": tenant_id}]},
    }


async def send_pending(session: AsyncSession, fhir: FHIRClient, *, limit: int = 20, now: dt.datetime) -> int:
    """Send unsent outbox bundles (caller sets the tenant). Returns the number sent; failures are retried later."""
    rows = (
        await session.scalars(
            select(FhirOutboxRow)
            .where(FhirOutboxRow.sent_at.is_(None))
            .order_by(FhirOutboxRow.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    ).all()
    sent = 0
    for row in rows:
        try:
            await fhir.post_bundle(row.bundle_json)
        except Exception as exc:  # noqa: BLE001 (any failure → retry later, recorded)
            row.attempts += 1
            row.last_error = type(exc).__name__
            log.warning("fhir_outbox.send_failed", attempts=row.attempts, error_type=type(exc).__name__)
            continue
        row.sent_at = now
        row.attempts += 1
        sent += 1
    await session.flush()
    return sent
