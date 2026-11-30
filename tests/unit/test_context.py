from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal as D
from typing import Any

import httpx
import pytest

from knowledge_base.memory import InMemoryKB
from services.common.auth import Principal, Role
from services.common.config import FHIRSettings
from services.context.access import FacilityResolver, FhirCareTeamResolver
from services.context.assemble import assemble
from services.context.cache import InMemoryCache, context_key
from services.context.fhir_client import FHIRClient, FHIRNotFoundError, FHIRUnavailableError
from services.context.mapping import (
    MedRecord,
    age_years,
    map_allergies,
    map_dosage,
    map_observations,
    parse_datetime,
    quantity,
    sex,
)
from services.context.reconciliation import Evidence, classify, reconcile
from services.context.service import ContextService, FetchedContext
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity
from services.rule_engine.inputs import ActivityLabel, AllergyHistory, EvidenceSource, Sex
from tests.fhir_fake import AS_OF, FakeFHIR

SETTINGS = FHIRSettings(base_url="http://fhir.test/fhir", page_size=2)


@pytest.fixture(scope="module")
def norm(kb: InMemoryKB) -> Normaliser:
    return Normaliser(kb)


def service(fake: FakeFHIR, cache: InMemoryCache | None = None, settings: FHIRSettings = SETTINGS) -> ContextService:
    return ContextService(FHIRClient(settings, fake.transport()), cache or InMemoryCache(), settings, ttl_s=60,
                          hash_key="k", lab_loinc=("2160-0", "29463-7"))


# ------------------------------------------------------------------ FHIR client

async def test_client_paging_includes_and_read() -> None:
    fake = FakeFHIR()
    client = FHIRClient(SETTINGS, fake.transport())
    res = await client.search("MedicationRequest", {"patient": "Patient/p1", "_include": "x"})
    assert len(res.resources) == 4  # two pages of 2
    assert "Medication/amox" in res.included
    assert not res.truncated
    assert (await client.read("Patient", "p1"))["id"] == "p1"
    assert await client.capability()
    await client.aclose()


async def test_client_truncation_and_errors() -> None:
    fake = FakeFHIR(page_size=1)
    client = FHIRClient(FHIRSettings(base_url="http://fhir.test/fhir", page_size=1, max_pages=2), fake.transport())
    assert (await client.search("MedicationRequest", {})).truncated
    with pytest.raises(FHIRNotFoundError):
        await client.read("Patient", "nope")
    fake.fail_with("Observation", 503)
    with pytest.raises(FHIRUnavailableError, match="503"):
        await client.search("Observation", {})
    fake.fail_with("Condition", 400)
    with pytest.raises(FHIRUnavailableError, match="rejected"):
        await client.search("Condition", {})
    fake.timeout_on("Patient")
    with pytest.raises(FHIRUnavailableError, match="unreachable"):
        await client.read("Patient", "p1")
    fake.fail_with("metadata", 500)
    assert not await client.capability()


async def test_client_retries_once_on_5xx() -> None:
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(502) if calls["n"] == 1 else httpx.Response(200, json={"resourceType": "Patient", "id": "p"})

    client = FHIRClient(SETTINGS, httpx.MockTransport(handler))
    assert (await client.read("Patient", "p"))["id"] == "p"
    assert calls["n"] == 2


async def test_client_rejects_non_bundle_and_bad_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "Patient" in request.url.path:
            return httpx.Response(200, content=b"not json")
        return httpx.Response(200, json={"resourceType": "Patient"})

    client = FHIRClient(FHIRSettings(base_url="http://fhir.test/fhir", bearer_token="t"), httpx.MockTransport(handler))  # type: ignore[arg-type]
    with pytest.raises(FHIRUnavailableError, match="invalid JSON"):
        await client.read("Patient", "p")
    with pytest.raises(FHIRUnavailableError, match="Bundle"):
        await client.search("Condition", {})


async def test_post_bundle() -> None:
    fake = FakeFHIR()
    client = FHIRClient(SETTINGS, fake.transport())
    await client.post_bundle({"resourceType": "Bundle", "type": "transaction", "entry": []})
    assert fake.posted
    client_bad = FHIRClient(SETTINGS, httpx.MockTransport(lambda _: httpx.Response(422)))
    with pytest.raises(FHIRUnavailableError):
        await client_bad.post_bundle({})


# ------------------------------------------------------------------ mapping primitives

@pytest.mark.parametrize(("raw", "expected"), [
    ("2026-11-28", dt.datetime(2026, 11, 28, tzinfo=dt.UTC)),
    ("2026-11", dt.datetime(2026, 11, 1, tzinfo=dt.UTC)),
    ("1956", dt.datetime(1956, 1, 1, tzinfo=dt.UTC)),
    ("2026-11-28T09:30:00+05:30", dt.datetime(2026, 11, 28, 4, 0, tzinfo=dt.UTC)),
    ("2026-11-28T09:30:00", dt.datetime(2026, 11, 28, 9, 30, tzinfo=dt.UTC)),
    ("garbage", None), (None, None), ("", None),
])
def test_parse_datetime(raw: object, expected: dt.datetime | None) -> None:
    got = parse_datetime(raw)
    assert got == expected


@pytest.mark.parametrize(("born", "age"), [("1956-05-01", 70), ("1956-12-01", 69), ("2030-01-01", None), (None, None)])
def test_age(born: str | None, age: int | None) -> None:
    got = age_years({"birthDate": born} if born else {}, AS_OF)
    assert got == (D(age) if age is not None else None)


def test_sex_and_quantity() -> None:
    assert sex({"gender": "female"}) is Sex.FEMALE
    assert sex({"gender": "x"}) is Sex.UNKNOWN
    assert quantity({"value": 5, "unit": "mcg"}) == Quantity(value=D(5), unit="ug")
    assert quantity({"value": 5, "code": "mg", "system": "http://unitsofmeasure.org", "unit": "milligram"}).unit == "mg"  # type: ignore[union-attr]
    assert quantity({"value": True, "unit": "mg"}) is None
    assert quantity({"value": "x", "unit": "mg"}) is None
    assert quantity("nope") is None


def test_dosage_with_max_dose_per_period() -> None:
    dose, route = map_dosage([{
        "doseAndRate": [{"doseQuantity": {"value": 500, "unit": "mg"}}],
        "asNeededBoolean": True,
        "maxDosePerPeriod": {"numerator": {"value": 3000, "unit": "mg"}, "denominator": {"value": 1, "unit": "d"}},
        "route": {"text": "PO"},
    }])
    assert dose.as_needed
    assert dose.max_administrations_per_day == D(6)
    assert route == "oral"
    empty, no_route = map_dosage(None)
    assert empty.dose is None and no_route is None
    bad_period, _ = map_dosage([{"timing": {"repeat": {"frequency": 0, "period": 1}}}])
    assert bad_period.timing is None


def test_observations_mapping() -> None:
    obs = map_observations([
        {"status": "final", "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]},
         "effectivePeriod": {"start": "2026-11-01"}, "valueQuantity": {"value": 1.1, "code": "mg/dL",
                                                                        "system": "http://unitsofmeasure.org"}},
        {"status": "final", "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]}},  # no value
    ])
    assert len(obs) == 1
    assert obs[0].value == Quantity(value=D("1.1"), unit="mg/dL")


def test_allergy_mapping_paths(kb: InMemoryKB, norm: Normaliser) -> None:
    status, allergies = map_allergies([
        {"id": "a", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "SYN-SUB-0008"}]}},
        {"id": "b", "code": {"coding": [{"system": "https://som.health/fhir/CodeSystem/kb-allergy-class",
                                         "code": "cls.nsaids"}]}, "verificationStatus": {"coding": [{"code": "odd"}]}},
        {"id": "c", "code": {"text": "Cephalexin"}, "criticality": "low"},
        {"id": "d", "code": {"text": "synthamol"}},  # fuzzy text never maps an allergen
    ], kb, norm)
    assert status is AllergyHistory.AVAILABLE
    by_id = {a.record_id: a for a in allergies}
    assert by_id["AllergyIntolerance/a"].ingredient_id == "ing.amoxicillin"
    assert by_id["AllergyIntolerance/b"].allergy_class_code == "cls.nsaids"
    assert by_id["AllergyIntolerance/b"].verification.value == "unconfirmed"
    assert by_id["AllergyIntolerance/c"].ingredient_id == "ing.cefalexin"
    assert not by_id["AllergyIntolerance/d"].mapped


def test_no_known_allergy(kb: InMemoryKB, norm: Normaliser) -> None:
    nka = {"id": "n", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "716186003"}]},
           "clinicalStatus": {"coding": [{"code": "active"}]}}
    assert map_allergies([nka], kb, norm) == (AllergyHistory.NO_KNOWN_ALLERGIES, ())
    assert map_allergies([], kb, norm) == (AllergyHistory.AVAILABLE, ())


# ------------------------------------------------------------------ reconciliation

def rec(source: str, status: str, days_ago: int | None = 10, **kw: Any) -> MedRecord:
    return MedRecord(source=source, reference=f"{source}/{status}/{days_ago}", status=status,  # type: ignore[arg-type]
                     text=kw.pop("text", "Synfarin 5"),
                     date=AS_OF - dt.timedelta(days=days_ago) if days_ago is not None else None, **kw)


@pytest.mark.parametrize(("record", "evidence"), [
    (rec("request", "active"), Evidence.POSITIVE),
    (rec("request", "active", validity_end=AS_OF - dt.timedelta(days=1)), Evidence.TERMINAL),
    (rec("request", "completed"), Evidence.TERMINAL),
    (rec("request", "on-hold"), Evidence.INDETERMINATE),
    (rec("dispense", "completed", 20, days_supply=D(30)), Evidence.POSITIVE),
    (rec("dispense", "completed", 50, days_supply=D(30)), Evidence.POSITIVE),   # 30 + 30 grace
    (rec("dispense", "completed", 70, days_supply=D(30)), Evidence.TERMINAL),
    (rec("dispense", "completed", 5), Evidence.INDETERMINATE),                  # no days supply
    (rec("dispense", "in-progress", 5, days_supply=D(30)), Evidence.INDETERMINATE),
    (rec("dispense", "completed", -1, days_supply=D(30)), Evidence.INDETERMINATE),  # future
    (rec("statement", "active"), Evidence.POSITIVE),
    (rec("statement", "not-taken"), Evidence.TERMINAL),
    (rec("statement", "intended"), Evidence.INDETERMINATE),
])
def test_classify(record: MedRecord, evidence: Evidence) -> None:
    assert classify(record, AS_OF, D(30)) is evidence


@pytest.mark.parametrize(("records", "label", "evidence"), [
    ([rec("request", "active")], ActivityLabel.CONFIRMED_ACTIVE, {EvidenceSource.PRESCRIBED}),
    ([rec("request", "active"), rec("dispense", "completed", 5, days_supply=D(30))],
     ActivityLabel.CONFIRMED_ACTIVE, {EvidenceSource.PRESCRIBED, EvidenceSource.DISPENSED}),
    ([rec("request", "active", 20), rec("statement", "stopped", 2)], ActivityLabel.LIKELY_ACTIVE,
     {EvidenceSource.PRESCRIBED}),
    ([rec("statement", "active")], ActivityLabel.LIKELY_ACTIVE, {EvidenceSource.REPORTED}),
    ([rec("request", "on-hold"), rec("request", "completed", 90)], ActivityLabel.UNKNOWN, {EvidenceSource.PRESCRIBED}),
    ([rec("request", "completed"), rec("dispense", "completed", 200, days_supply=D(30))], ActivityLabel.HISTORICAL,
     {EvidenceSource.PRESCRIBED, EvidenceSource.DISPENSED}),
])
def test_label_rules(norm: Normaliser, records: list[MedRecord], label: ActivityLabel,
                     evidence: set[EvidenceSource]) -> None:
    (entry,) = reconcile(records, norm, AS_OF, D(30))
    assert entry.activity is label
    assert entry.evidence == frozenset(evidence)


def test_generic_request_merges_with_brand_dispense(norm: Normaliser) -> None:
    records = [rec("request", "active", text="Warfarin 5 mg"), rec("dispense", "completed", 3, days_supply=D(30))]
    (entry,) = reconcile(records, norm, AS_OF, D(30))
    assert entry.product_id == "prd.synfarin-5"
    assert entry.evidence == {EvidenceSource.PRESCRIBED, EvidenceSource.DISPENSED}


def test_different_products_same_ingredient_stay_separate(norm: Normaliser) -> None:
    records = [rec("request", "active", text="Synthamol 500"), rec("request", "active", 3, text="Synthamol Suspension")]
    assert len(reconcile(records, norm, AS_OF, D(30))) == 2


def test_unresolved_records_group_by_code_or_text(norm: Normaliser) -> None:
    records = [rec("request", "active", text="Qwertyx"), rec("statement", "active", 2, text="qwertyx"),
               MedRecord(source="request", reference="MedicationRequest/z", status="active", code="UNKNOWN-1")]
    entries = reconcile(records, norm, AS_OF, D(30))
    assert len(entries) == 2
    assert all(e.resolution.value == "unresolved" for e in entries)


def test_reconcile_deterministic_under_permutation(norm: Normaliser) -> None:
    from services.context.mapping import map_dispenses, map_requests, map_statements  # noqa: PLC0415
    from tests.fhir_fake import patient_record  # noqa: PLC0415

    r = patient_record()
    inc = {f"Medication/{m['id']}": m for m in r["Medication"]}
    records = [*map_requests(r["MedicationRequest"], inc), *map_dispenses(r["MedicationDispense"], inc),
               *map_statements(r["MedicationStatement"], inc)]
    a = reconcile(records, norm, AS_OF, D(30))
    b = reconcile(list(reversed(records)), norm, AS_OF, D(30))
    assert a == b


# ------------------------------------------------------------------ context service + assemble

async def test_full_context_assembles_expected_labels(kb: InMemoryKB, norm: Normaliser) -> None:
    fake = FakeFHIR()
    fetched = await service(fake).get("t1", "Patient/p1", AS_OF)
    assert fetched.history_available and not fetched.unavailable
    ctx = assemble(fetched, kb, norm, AS_OF, D(30))
    labels = {e.display: e.activity for e in ctx.history}
    assert labels == {
        "Synfarin 5": ActivityLabel.CONFIRMED_ACTIVE,
        "Synformin 500": ActivityLabel.CONFIRMED_ACTIVE,
        "Synprazole 20": ActivityLabel.HISTORICAL,
        "Synthamol 500": ActivityLabel.LIKELY_ACTIVE,
        "Synamox 500": ActivityLabel.HISTORICAL,
        "Synaspirin 75": ActivityLabel.UNKNOWN,
    }
    assert ctx.patient.age_years == D(70)
    assert ctx.patient.allergies[0].ingredient_id == "ing.amoxicillin"
    assert {o.code for o in ctx.patient.observations} == {"2160-0", "29463-7"}
    assert ctx.facility_ref == "Organization/f1"
    warf = next(e for e in ctx.history if e.display == "Synfarin 5")
    assert warf.route == "oral"
    assert warf.dosage.timing is not None


async def test_cache_hit_and_invalidate() -> None:
    fake, cache = FakeFHIR(), InMemoryCache()
    svc = service(fake, cache)
    await svc.get("t1", "Patient/p1", AS_OF)
    n = len(fake.calls)
    again = await svc.get("t1", "Patient/p1", AS_OF)
    assert again.from_cache and len(fake.calls) == n
    await svc.invalidate("t1", "Patient/p1")
    assert not (await svc.get("t1", "Patient/p1", AS_OF)).from_cache
    assert "Patient/p1" not in context_key("t1", "Patient/p1", "k")


async def test_partial_failure_marks_source_and_is_not_cached(kb: InMemoryKB, norm: Normaliser) -> None:
    fake, cache = FakeFHIR(), InMemoryCache()
    fake.fail_with("Observation")
    fake.fail_with("AllergyIntolerance")
    fetched = await service(fake, cache).get("t1", "Patient/p1", AS_OF)
    assert fetched.unavailable == {"Observation", "AllergyIntolerance"}
    assert fetched.history_available
    ctx = assemble(fetched, kb, norm, AS_OF, D(30))
    assert not ctx.patient.labs_available
    assert ctx.patient.allergy_history is AllergyHistory.UNAVAILABLE
    assert await cache.get(context_key("t1", "Patient/p1", "k")) is None


async def test_medication_source_down_means_history_unavailable(kb: InMemoryKB, norm: Normaliser) -> None:
    fake = FakeFHIR()
    fake.fail_with("MedicationDispense")
    fetched = await service(fake).get("t1", "Patient/p1", AS_OF)
    assert not fetched.history_available
    assert assemble(fetched, kb, norm, AS_OF, D(30)).history == ()


async def test_patient_down_and_not_found(kb: InMemoryKB, norm: Normaliser) -> None:
    fake = FakeFHIR()
    fake.timeout_on("Patient")
    fetched = await service(fake).get("t1", "Patient/p1", AS_OF)
    assert fetched.patient is None
    ctx = assemble(fetched, kb, norm, AS_OF, D(30))
    assert ctx.patient.allergy_history is AllergyHistory.UNAVAILABLE and not ctx.patient.history_available
    with pytest.raises(FHIRNotFoundError):
        await service(FakeFHIR()).get("t1", "Patient/zzz", AS_OF)
    with pytest.raises(ValueError, match="Patient/"):
        await service(FakeFHIR()).get("t1", "Practitioner/x", AS_OF)


async def test_budget_exceeded_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = service(FakeFHIR(), settings=FHIRSettings(base_url="http://fhir.test/fhir", context_budget_s=0.01))

    async def slow(*_: Any) -> FetchedContext:
        await asyncio.sleep(1)
        raise AssertionError

    monkeypatch.setattr(svc, "_fetch", slow)
    fetched = await svc.get("t1", "Patient/p1", AS_OF)
    assert fetched.patient is None
    assert "time budget" in fetched.warnings[0]


async def test_cache_outage_is_tolerated() -> None:
    class Broken(InMemoryCache):
        async def get(self, key: str) -> str | None:
            raise ConnectionError

        async def set(self, key: str, value: str, ttl_s: int) -> None:
            raise ConnectionError

    fetched = await service(FakeFHIR(), Broken()).get("t1", "Patient/p1", AS_OF)
    assert fetched.patient is not None


async def test_truncation_warning() -> None:
    svc = service(FakeFHIR(page_size=1), settings=FHIRSettings(base_url="http://fhir.test/fhir", max_pages=1))
    fetched = await svc.get("t1", "Patient/p1", AS_OF)
    assert any("truncated" in w for w in fetched.warnings)


def test_fetched_context_roundtrip() -> None:
    ctx = FetchedContext(patient={"id": "p"}, resources={"Condition": []}, unavailable=frozenset({"Observation"}),
                         warnings=("w",))
    back = FetchedContext.from_json(ctx.to_json())
    assert back.from_cache and back.unavailable == {"Observation"} and back.patient == {"id": "p"}


async def test_inmemory_cache_ttl_and_nx() -> None:
    c = InMemoryCache()
    assert await c.set_if_absent("k", "v", 60)
    assert not await c.set_if_absent("k", "v2", 60)
    await c.set("e", "x", -1)
    assert await c.get("e") is None


async def test_redis_cache_with_fakeredis() -> None:
    import fakeredis  # noqa: PLC0415

    from services.context.cache import RedisCache  # noqa: PLC0415

    c = RedisCache(fakeredis.FakeAsyncRedis())
    await c.set("a", "1", 60)
    assert await c.get("a") == "1"
    assert await c.set_if_absent("b", "2", 60)
    assert not await c.set_if_absent("b", "3", 60)
    await c.delete("a")
    assert await c.get("a") is None


# ------------------------------------------------------------------ access

async def test_care_team_resolver() -> None:
    client = FHIRClient(SETTINGS, FakeFHIR().transport())
    resolver = FhirCareTeamResolver(client)
    doc = Principal(user_id="u-doc", tenant_id="t1", roles=frozenset({Role.DOCTOR}), fhir_user="Practitioner/doc-1")
    other = Principal(user_id="u-2", tenant_id="t1", roles=frozenset({Role.DOCTOR}), fhir_user="Practitioner/doc-9")
    patient = {"managingOrganization": {"reference": "Organization/f1"}}
    a = await resolver.resolve(doc, "Patient/p1", patient)
    assert a.facility_id == "f1" and a.care_team_user_ids == {"u-doc"}
    assert (await resolver.resolve(other, "Patient/p1", patient)).care_team_user_ids == frozenset()
    dev = await FacilityResolver().resolve(other, "Patient/p1", patient)
    assert dev.care_team_user_ids == {"u-2"}


async def test_condition_source_down_sets_flag(kb: InMemoryKB, norm: Normaliser) -> None:
    fake = FakeFHIR()
    fake.fail_with("Condition")
    fetched = await service(fake).get("t1", "Patient/p1", AS_OF)
    ctx = assemble(fetched, kb, norm, AS_OF, D(30))
    assert not ctx.patient.conditions_available
    assert ctx.patient.history_available and ctx.patient.labs_available
