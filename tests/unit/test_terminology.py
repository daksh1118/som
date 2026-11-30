"""SNOMED subsumption via the terminology service (S4) and its degradation row.

Specification: "terminology down → cached maps + warning". No path may silently lose
condition matching: without a map the affected checks are PARTIAL with a reason.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
from collections.abc import Callable
from types import MappingProxyType
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from knowledge_base.domain import ConditionCodeSystem, DrugDisease, Severity
from knowledge_base.memory import InMemoryKB
from services.common.config import TerminologySettings
from services.context.cache import InMemoryCache
from services.context.terminology import (
    BANNER_TERMINOLOGY_CACHED,
    BANNER_TERMINOLOGY_DOWN,
    TerminologyClient,
    TerminologyService,
    TerminologyUnavailableError,
    is_sctid,
)
from services.normalizer.normaliser import Normaliser
from services.rule_engine.checks.helpers import SNOMED, code_matches, hierarchy_reasons
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import (
    ActivityLabel,
    Condition,
    EngineInput,
    Hierarchy,
    MedicationEntry,
    PatientContext,
)
from services.rule_engine.policy import load_policy
from services.rule_engine.results import CheckCode, CheckStatus

MI, HEART, DISEASE = "22298006", "56265001", "64572001"
URL = "http://term.test/fhir"


def expansion(*codes: str) -> dict[str, Any]:
    return {"resourceType": "ValueSet", "expansion": {"contains": [{"system": SNOMED, "code": c} for c in codes]}}


class FakeTerm:
    """FHIR terminology fake: answers ``>>code`` expansions from a fixed hierarchy."""

    def __init__(self) -> None:
        self.hierarchy = {MI: (MI, HEART, DISEASE), "195967001": ("195967001", DISEASE)}
        self.calls: list[httpx.Request] = []
        self.mode = "ok"

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.mode == "down":
            raise httpx.ConnectError("refused")
        if self.mode == "500":
            return httpx.Response(500)
        if self.mode == "garbage":
            return httpx.Response(200, content=b"not json")
        code = request.url.params["url"].rsplit(">>", 1)[1]
        return httpx.Response(200, json=expansion(*self.hierarchy.get(code, ())))

    def client(self, **kw: Any) -> TerminologyClient:
        return TerminologyClient(TerminologySettings(base_url=URL, **kw), httpx.MockTransport(self.handle))


def snomed(code: str, **kw: Any) -> Condition:
    return Condition(system=SNOMED, code=code, **kw)


# ---------------------------------------------------------------------------- client


async def test_client_returns_proper_ancestors_sorted() -> None:
    fake = FakeTerm()
    client = fake.client(snomed_version="http://snomed.info/sct/1121000189102")
    assert await client.ancestors(MI) == tuple(sorted((HEART, DISEASE)))
    params = fake.calls[0].url.params
    assert params["url"] == f"{SNOMED}?fhir_vs=ecl/>>{MI}"
    assert params["system-version"] == "http://snomed.info/sct/1121000189102"
    await client.aclose()


@pytest.mark.parametrize("mode", ["down", "500", "garbage"])
async def test_client_failures_are_typed(mode: str) -> None:
    fake = FakeTerm()
    fake.mode = mode
    with pytest.raises(TerminologyUnavailableError):
        await fake.client().ancestors(MI)


async def test_unknown_concept_is_unavailable_not_empty() -> None:
    with pytest.raises(TerminologyUnavailableError, match="not found"):
        await FakeTerm().client().ancestors("123456789")


@pytest.mark.parametrize("code", ["K25", "0123456", "123", "1) OR (>>64572001", ""])
async def test_non_sctid_never_reaches_ecl(code: str) -> None:
    fake = FakeTerm()
    assert not is_sctid(code)
    with pytest.raises(ValueError, match="SNOMED"):
        await fake.client().ancestors(code)
    assert fake.calls == []


def test_client_requires_url_and_sends_token() -> None:
    with pytest.raises(ValueError, match="base_url"):
        TerminologyClient(TerminologySettings())
    seen: list[str] = []

    def handle(r: httpx.Request) -> httpx.Response:
        seen.append(r.headers["Authorization"])
        return httpx.Response(200, json=expansion(MI))

    c = TerminologyClient(TerminologySettings(base_url=URL, bearer_token=SecretStr("t0k")), httpx.MockTransport(handle))
    assert asyncio.run(c.ancestors(MI)) == ()
    assert seen == ["Bearer t0k"]


# ---------------------------------------------------------------------------- service


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


def service(fake: FakeTerm, clock: Callable[[], float] | None = None, **kw: Any) -> TerminologyService:
    settings = TerminologySettings(base_url=URL, **kw)
    return TerminologyService(fake.client(**kw), InMemoryCache(), settings, clock=clock or Clock())


def patient(*conds: Condition) -> PatientContext:
    return PatientContext(conditions=conds)


async def test_not_configured_is_a_passthrough() -> None:
    svc = TerminologyService(None, InMemoryCache(), TerminologySettings())
    p = patient(snomed(MI))
    out = await svc.expand(p)
    assert not svc.enabled
    assert out.patient is p and out.banners == () and out.outcome == "not_used"


async def test_expands_snomed_only_and_dedupes_calls() -> None:
    fake = FakeTerm()
    icd = Condition(system="http://hl7.org/fhir/sid/icd-10", code="I21")
    out = await service(fake).expand(patient(snomed(MI), icd, snomed(MI, clinical_status="resolved")))
    a, b, c = out.patient.conditions
    assert a.ancestors == tuple(sorted((HEART, DISEASE))) and a.hierarchy is Hierarchy.EXPANDED
    assert b == icd
    assert c.hierarchy is Hierarchy.EXPANDED
    assert len(fake.calls) == 1
    assert out.banners == () and out.outcome == "expanded"


async def test_fresh_cache_avoids_calls_then_stale_refreshes() -> None:
    fake, clock = FakeTerm(), Clock()
    svc = service(fake, clock, refresh_s=3600)
    await svc.expand(patient(snomed(MI)))
    await svc.expand(patient(snomed(MI)))
    assert len(fake.calls) == 1
    clock.t += 3601
    await svc.expand(patient(snomed(MI)))
    assert len(fake.calls) == 2


async def test_down_with_cached_map_uses_it_with_warning() -> None:
    fake, clock = FakeTerm(), Clock()
    svc = service(fake, clock, refresh_s=3600)
    await svc.expand(patient(snomed(MI)))
    fake.mode, clock.t = "down", clock.t + 7200
    out = await svc.expand(patient(snomed(MI)))
    (c,) = out.patient.conditions
    assert c.hierarchy is Hierarchy.CACHED and DISEASE in c.ancestors
    assert out.banners == (BANNER_TERMINOLOGY_CACHED,) and out.outcome == "cached"


async def test_shared_cache_survives_process_restart() -> None:
    fake, clock, shared = FakeTerm(), Clock(), InMemoryCache()
    settings = TerminologySettings(base_url=URL, refresh_s=60)
    await TerminologyService(fake.client(), shared, settings, clock=clock).expand(patient(snomed(MI)))
    fake.mode, clock.t = "500", clock.t + 120
    out = await TerminologyService(fake.client(), shared, settings, clock=clock).expand(patient(snomed(MI)))
    assert out.patient.conditions[0].hierarchy is Hierarchy.CACHED


async def test_down_without_cache_is_unavailable_with_banner() -> None:
    fake = FakeTerm()
    fake.mode = "down"
    out = await service(fake).expand(patient(snomed(MI), snomed("K25")))
    assert {c.hierarchy for c in out.patient.conditions} == {Hierarchy.UNAVAILABLE}
    assert all(c.ancestors == () for c in out.patient.conditions)
    assert out.banners == (BANNER_TERMINOLOGY_DOWN,) and out.outcome == "unavailable"


async def test_cache_older_than_ttl_is_not_used() -> None:
    fake, clock = FakeTerm(), Clock()
    svc = service(fake, clock, refresh_s=60, cache_ttl_s=3600)
    await svc.expand(patient(snomed(MI)))
    fake.mode, clock.t = "down", clock.t + 3601
    out = await svc.expand(patient(snomed(MI)))
    assert out.patient.conditions[0].hierarchy is Hierarchy.UNAVAILABLE


async def test_budget_exceeded_degrades() -> None:
    class Slow(TerminologyClient):
        async def ancestors(self, code: str) -> tuple[str, ...]:
            await asyncio.sleep(1)
            return ()

    settings = TerminologySettings(base_url=URL, budget_s=0.05)
    svc = TerminologyService(Slow(settings), InMemoryCache(), settings)
    out = await svc.expand(patient(snomed(MI)))
    assert out.patient.conditions[0].hierarchy is Hierarchy.UNAVAILABLE


async def test_cache_outage_is_tolerated() -> None:
    class Down(InMemoryCache):
        async def get(self, key: str) -> str | None:
            raise ConnectionError

        async def set(self, key: str, value: str, ttl_s: int) -> None:
            raise ConnectionError

    fake = FakeTerm()
    svc = TerminologyService(fake.client(), Down(), TerminologySettings(base_url=URL))
    out = await svc.expand(patient(snomed(MI)))
    assert out.patient.conditions[0].hierarchy is Hierarchy.EXPANDED


async def test_corrupt_cache_entry_is_ignored() -> None:
    cache = InMemoryCache()
    await cache.set(f"term:snomed:anc:{MI}", "{broken", 60)
    fake = FakeTerm()
    fake.mode = "down"
    svc = TerminologyService(fake.client(), cache, TerminologySettings(base_url=URL))
    assert (await svc.expand(patient(snomed(MI)))).patient.conditions[0].hierarchy is Hierarchy.UNAVAILABLE
    await cache.set(f"term:snomed:anc:{MI}", json.dumps({"a": [DISEASE], "t": 9e18}), 60)
    assert (await svc.expand(patient(snomed(MI)))).patient.conditions[0].hierarchy is Hierarchy.EXPANDED


async def test_codes_beyond_cap_are_unavailable() -> None:
    fake = FakeTerm()
    out = await service(fake, max_codes=1).expand(patient(snomed(MI), snomed("195967001")))
    assert [c.hierarchy for c in out.patient.conditions] == [Hierarchy.EXPANDED, Hierarchy.UNAVAILABLE]


# ---------------------------------------------------------------------------- matching + checks


def test_code_matches_uses_ancestors_for_snomed_only() -> None:
    policy = load_policy().policy
    c = snomed(MI, ancestors=(HEART, DISEASE), hierarchy=Hierarchy.EXPANDED)
    assert code_matches(policy, SNOMED, HEART, c)
    assert code_matches(policy, SNOMED, MI, c)
    assert not code_matches(policy, SNOMED, "195967001", c)
    assert not code_matches(policy, "http://hl7.org/fhir/sid/icd-10", HEART, c)


def test_hierarchy_reasons() -> None:
    assert hierarchy_reasons([snomed(MI, hierarchy=Hierarchy.CACHED)]) == []
    assert hierarchy_reasons([Condition(system="x", code="1", hierarchy=Hierarchy.UNAVAILABLE)]) == []
    assert hierarchy_reasons([snomed(MI, hierarchy=Hierarchy.UNAVAILABLE)] * 2) == [
        "SNOMED hierarchy unavailable for 2 condition(s): only exact condition codes were matched."
    ]


def _kb_with_snomed_rule(kb: InMemoryKB) -> InMemoryKB:
    rule = DrugDisease(
        ingredient_id="ing.ibuprofen",
        condition_code_system=ConditionCodeSystem(SNOMED),
        condition_code=HEART,
        severity=Severity.MAJOR,
        note="SYNTHETIC placeholder note.",
        source_ref="SYNTHETIC-TEST#snomed",
    )
    by = dict(kb.drug_disease_by_ingredient)
    by["ing.ibuprofen"] = (*by.get("ing.ibuprofen", ()), rule)
    return dataclasses.replace(kb, drug_disease_by_ingredient=MappingProxyType(by))


def _input(kb: InMemoryKB, cond: Condition) -> EngineInput:
    res = Normaliser(kb).resolve(text="Synbrufen 400")
    med = MedicationEntry(
        entry_id="m1",
        display="Synbrufen 400",
        activity=ActivityLabel.DRAFT,
        resolution=res.status,
        product_id=res.product_id,
        components=res.components,
        route="oral",
    )
    return EngineInput(as_of=dt.datetime(2026, 11, 30, tzinfo=dt.UTC), medications=(med,), patient=patient(cond))


def test_c04_subsumption_finds_broader_rule(kb: InMemoryKB) -> None:
    k = _kb_with_snomed_rule(kb)
    expanded = snomed(MI, ancestors=(HEART, DISEASE), hierarchy=Hierarchy.EXPANDED)
    res = evaluate(_input(k, expanded), k, load_policy())
    c04 = next(c for c in res.checks if c.code is CheckCode.C04)
    assert c04.status is CheckStatus.PERFORMED
    assert [f.details["rule_condition_code"] for f in c04.findings] == [HEART]

    exact_only = snomed(MI, hierarchy=Hierarchy.UNAVAILABLE)
    res = evaluate(_input(k, exact_only), k, load_policy())
    c04 = next(c for c in res.checks if c.code is CheckCode.C04)
    assert c04.status is CheckStatus.PARTIAL and c04.findings == ()
    assert not res.may_state_no_problems
