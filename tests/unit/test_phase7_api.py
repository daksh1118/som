"""Phase 7 backend support: /v1/me, /v1/config/ui, the medication timeline and KB release views."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from knowledge_base.domain import ReleaseStatus
from knowledge_base.memory import InMemoryKB
from knowledge_base.repository import ReleaseSummary
from services.agent_api.routes_admin import ReleaseView
from services.context.mapping import MedRecord
from services.context.reconciliation import Evidence, reconcile, timeline
from services.normalizer.normaliser import Normaliser
from services.rule_engine.inputs import ActivityLabel
from tests.unit.test_api import api, fake  # noqa: F401 (fixtures)

AS_OF = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
GRACE = Decimal(30)


def _days(n: int) -> dt.datetime:
    return AS_OF - dt.timedelta(days=n)


def test_me_and_ui_config(api: TestClient) -> None:  # noqa: F811
    me = api.get("/v1/me").json()
    assert me == {"user_id": "u-doc", "tenant_id": "t1", "roles": ["doctor"], "fhir_user": "Practitioner/doc-1",
                  "department": None}
    cfg = api.get("/v1/config/ui").json()
    assert [c["code"] for c in cfg["checks"]] == [f"C{i:02d}" for i in range(1, 15)]
    reasons = {r["code"]: r for r in cfg["override_reasons"]}
    assert reasons["other"]["requires_comment"] is True
    assert reasons["dose-adjusted"]["requires_comment"] is False
    assert cfg["languages"] == ["en", "hi", "hinglish"]
    assert cfg["policy_version"]


def test_timeline_requires_audit_store(api: TestClient) -> None:  # noqa: F811
    r = api.get("/v1/patients/p1/medication-timeline")
    assert r.status_code == 503
    assert api.get("/v1/patients/bad%20id/medication-timeline").status_code == 422


def test_new_routes_in_openapi(api: TestClient) -> None:  # noqa: F811
    paths = api.get("/openapi.json").json()["paths"]
    assert {"/v1/me", "/v1/config/ui", "/v1/patients/{patient_id}/medication-timeline",
            "/v1/kb/releases/{release_id}/retire"} <= set(paths)


def test_timeline_matches_reconcile(kb: InMemoryKB) -> None:
    norm = Normaliser(kb)
    records = [
        MedRecord(source="request", reference="MedicationRequest/r1", status="active", text="Synfarin 5",
                  date=_days(100)),
        MedRecord(source="dispense", reference="MedicationDispense/d1", status="completed", text="Synfarin 5",
                  date=_days(20), days_supply=Decimal(30)),
        MedRecord(source="dispense", reference="MedicationDispense/d2", status="completed", text="Synformin 500",
                  date=_days(200), days_supply=Decimal(30)),
        MedRecord(source="statement", reference="MedicationStatement/s1", status="active", text="Synthamol 500"),
    ]
    items = timeline(records, norm, AS_OF, GRACE)
    assert [t.entry for t in items] == list(reconcile(records, norm, AS_OF, GRACE))
    by_id = {t.entry.entry_id: t for t in items}
    warf = next(t for t in items if t.entry.display == "Synfarin 5")
    assert warf.entry.activity is ActivityLabel.CONFIRMED_ACTIVE
    assert [r.reference for r in warf.records] == ["MedicationRequest/r1", "MedicationDispense/d1"]  # oldest first
    d1 = warf.records[1]
    assert d1.covered_until == _days(20) + dt.timedelta(days=60)
    assert d1.classification is Evidence.POSITIVE
    met = by_id["MedicationDispense/d2"]
    assert met.entry.activity is ActivityLabel.HISTORICAL
    assert met.records[0].classification is Evidence.TERMINAL
    stmt = by_id["MedicationStatement/s1"]
    assert stmt.records[0].covered_until is None and stmt.records[0].date is None


def test_release_view_of_summary() -> None:
    rid = uuid.uuid4()
    s = ReleaseSummary(id=rid, version="1", status=ReleaseStatus.DRAFT, checksum="c" * 64, synthetic=True,
                       imported_by="a", approved_by=None,
                       gate_results={"evaluated_at": AS_OF.isoformat(),
                                     "results": [{"gate": "golden-suite", "passed": False, "detail": "x"}]})
    v = ReleaseView.of(s)
    assert v.id == str(rid) and v.status == "draft"
    assert v.gates_evaluated_at == AS_OF
    assert v.gates[0].passed is False
    empty = ReleaseView.of(ReleaseSummary(id=rid, version="1", status=ReleaseStatus.ACTIVE, checksum="c",
                                          synthetic=False, imported_by="a", approved_by="b"))
    assert empty.gates == [] and empty.gates_evaluated_at is None


def test_problem_extension_cannot_shadow_standard_members() -> None:
    from services.common.errors import KBReleaseStateError  # noqa: PLC0415

    p = KBReleaseStateError("x", status="retired", title="t").to_problem().model_dump()
    assert p["status"] == 409 and p["ext_status"] == "retired" and p["ext_title"] == "t"
