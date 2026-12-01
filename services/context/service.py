"""S3 patient-context fetch: FHIR searches in parallel, per-source availability, cached.

Degradation (specification §Graceful degradation):

* Patient read fails → the whole history is unavailable. The check runs on the drafts only
  and the response carries the banner "patient history unavailable".
* One search fails (e.g. Observation) → only that source is marked unavailable. Checks
  depending on it report NOT_PERFORMED with that reason.
* A truncated search (page cap) is a warning on the result.

The raw fetched resources are cached per tenant and patient (pseudonymised key). Event
handlers (Phase 4 event worker, FHIR Subscriptions) call :meth:`ContextService.invalidate`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from services.common import metrics
from services.common.config import FHIRSettings
from services.common.errors import DependencyUnavailableError
from services.common.logs import get_logger
from services.context.cache import Cache, context_key
from services.context.fhir_client import (
    BatchEntry,
    BatchUnsupportedError,
    FHIRClient,
    FHIRNotFoundError,
    FHIRUnavailableError,
    SearchResult,
)

log = get_logger(__name__)

Resource = dict[str, Any]
SOURCES = (
    "MedicationRequest",
    "MedicationDispense",
    "MedicationStatement",
    "AllergyIntolerance",
    "Condition",
    "Observation",
)


@dataclass(frozen=True, slots=True)
class FetchedContext:
    """Raw FHIR context for one patient. ``unavailable`` lists sources that could not be fetched."""

    patient: Resource | None
    resources: dict[str, list[Resource]] = field(default_factory=dict)
    included: dict[str, Resource] = field(default_factory=dict)
    unavailable: frozenset[str] = frozenset()
    warnings: tuple[str, ...] = ()
    from_cache: bool = False

    @property
    def history_available(self) -> bool:
        """True if the patient and all medication sources were fetched."""
        return self.patient is not None and not (
            {"Patient", "MedicationRequest", "MedicationDispense", "MedicationStatement"} & self.unavailable
        )

    def to_json(self) -> str:
        """Serialise for the cache."""
        return json.dumps(
            {
                "patient": self.patient,
                "resources": self.resources,
                "included": self.included,
                "unavailable": sorted(self.unavailable),
                "warnings": list(self.warnings),
            }
        )

    @classmethod
    def from_json(cls, text: str) -> FetchedContext:
        """Deserialise from the cache."""
        d = json.loads(text)
        return cls(
            patient=d["patient"],
            resources=d["resources"],
            included=d["included"],
            unavailable=frozenset(d["unavailable"]),
            warnings=tuple(d["warnings"]),
            from_cache=True,
        )

    @classmethod
    def unavailable_all(cls, reason: str) -> FetchedContext:
        """Nothing could be fetched."""
        return cls(patient=None, unavailable=frozenset({"Patient", *SOURCES}), warnings=(reason,))


class ContextService:
    """Fetches and caches FHIR context. Its only external dependencies are the FHIR client and the cache."""

    def __init__(
        self,
        fhir: FHIRClient,
        cache: Cache,
        settings: FHIRSettings,
        *,
        ttl_s: int,
        hash_key: str,
        lab_loinc: tuple[str, ...] | Callable[[], tuple[str, ...]],
    ) -> None:
        self._fhir = fhir
        self._cache = cache
        self._settings = settings
        self._ttl = ttl_s
        self._hash_key = hash_key
        self._loinc = lab_loinc
        self._batch_supported = True
        self._batch_warned = False

    def _codes(self) -> tuple[str, ...]:
        return self._loinc() if callable(self._loinc) else self._loinc

    def _queries(self, patient_ref: str, as_of: dt.datetime) -> dict[str, dict[str, str]]:
        since = (as_of - dt.timedelta(days=self._settings.history_lookback_days)).date().isoformat()
        return {
            "MedicationRequest": {
                "patient": patient_ref,
                "authoredon": f"ge{since}",
                "_include": "MedicationRequest:medication",
            },
            "MedicationDispense": {
                "patient": patient_ref,
                "whenhandedover": f"ge{since}",
                "_include": "MedicationDispense:medication",
            },
            "MedicationStatement": {"patient": patient_ref, "_include": "MedicationStatement:medication"},
            "AllergyIntolerance": {"patient": patient_ref},
            "Condition": {"patient": patient_ref},
            "Observation": {
                "patient": patient_ref,
                "code": ",".join(f"http://loinc.org|{c}" for c in self._codes()),
                "date": f"ge{since}",
                "_sort": "-date",
            },
        }

    async def _fetch_batch(
        self, rid: str, queries: dict[str, dict[str, str]]
    ) -> tuple[Resource, list[SearchResult | BaseException]] | None:
        """Patient + first search pages in one ``batch`` round trip; None if the server rejects batches.

        Each entry keeps its own outcome, so a failed search marks only that source unavailable.
        """
        urls = [f"Patient/{rid}"] + [
            self._fhir.search_url(t, self._fhir.search_query(q)) for t, q in queries.items()
        ]
        try:
            answers = await self._fhir.batch(urls)
        except BatchUnsupportedError:
            if not self._batch_warned:
                log.warning("fhir.batch_unsupported")  # once per process; single requests from now on
                self._batch_warned = True
            self._batch_supported = False
            return None
        head, rest = answers[0], answers[1:]
        if head.status == 404:
            raise FHIRNotFoundError("Patient")
        if not 200 <= head.status < 300 or head.resource is None:
            raise FHIRUnavailableError(f"Patient read failed in batch ({head.status}).")

        async def page(rtype: str, entry: BatchEntry) -> SearchResult:
            if not 200 <= entry.status < 300 or entry.resource is None:
                raise FHIRUnavailableError(f"{rtype} search failed in batch ({entry.status}).")
            return await self._fhir.collect(rtype, entry.resource)

        results = await asyncio.gather(
            *(page(t, e) for t, e in zip(queries, rest, strict=True)), return_exceptions=True
        )
        return head.resource, list(results)

    async def _fetch(self, patient_ref: str, as_of: dt.datetime) -> FetchedContext:
        rtype, _, rid = patient_ref.partition("/")
        if rtype != "Patient" or not rid:
            raise ValueError("patient_ref must be 'Patient/<id>'")
        queries = self._queries(patient_ref, as_of)
        batched = None
        if self._settings.batch and self._batch_supported:
            try:
                batched = await self._fetch_batch(rid, queries)
            except FHIRNotFoundError:
                raise
            except DependencyUnavailableError:
                return FetchedContext.unavailable_all("Patient record could not be fetched.")
        if batched is not None:
            patient, results = batched
        else:
            try:
                patient = await self._fhir.read("Patient", rid)
            except FHIRNotFoundError:
                raise
            except DependencyUnavailableError:
                return FetchedContext.unavailable_all("Patient record could not be fetched.")
            results = list(
                await asyncio.gather(*(self._fhir.search(t, q) for t, q in queries.items()), return_exceptions=True)
            )
        resources: dict[str, list[Resource]] = {}
        included: dict[str, Resource] = {}
        unavailable: set[str] = set()
        warnings: list[str] = []
        for rtype_, res in zip(queries, results, strict=True):
            if isinstance(res, SearchResult):
                resources[rtype_] = list(res.resources)
                included.update(res.included)
                if res.truncated:
                    warnings.append(f"{rtype_} history truncated at the page limit.")
            else:
                unavailable.add(rtype_)
                warnings.append(f"{rtype_} could not be fetched.")
                log.warning("context.source_unavailable", source=rtype_, error_type=type(res).__name__)
        return FetchedContext(
            patient=patient,
            resources=resources,
            included=included,
            unavailable=frozenset(unavailable),
            warnings=tuple(warnings),
        )

    async def get(self, tenant_id: str, patient_ref: str, as_of: dt.datetime) -> FetchedContext:
        """Cached context, or fetched within the S3 budget (degrades to 'unavailable' on timeout).

        Raises:
            FHIRNotFoundError: the patient does not exist (a client error, not a degradation).
        """
        key = context_key(tenant_id, patient_ref, self._hash_key)
        try:
            cached = await self._cache.get(key)
        except Exception as exc:  # noqa: BLE001 (cache outage must not fail the check)
            log.warning("context.cache_unavailable", error_type=type(exc).__name__)
            metrics.degraded("cache", "bypassed")
            cached = None
        if cached is not None:
            return FetchedContext.from_json(cached)
        try:
            ctx = await asyncio.wait_for(self._fetch(patient_ref, as_of), timeout=self._settings.context_budget_s)
        except TimeoutError:
            log.warning("context.budget_exceeded", budget_s=self._settings.context_budget_s)
            metrics.degraded("fhir", "budget_exceeded")
            return FetchedContext.unavailable_all("Patient history fetch exceeded its time budget.")
        if not ctx.unavailable:  # cache only complete fetches
            try:
                await self._cache.set(key, ctx.to_json(), self._ttl)
            except Exception as exc:  # noqa: BLE001
                log.warning("context.cache_write_failed", error_type=type(exc).__name__)
        return ctx

    async def invalidate(self, tenant_id: str, patient_ref: str) -> None:
        """Drop the cached context (called on MedicationDispense/Observation/AllergyIntolerance events).

        A cache outage must not stop the recheck: while Redis is down nothing is served from it,
        and entries written before the outage expire within ``context_ttl_s``.
        """
        try:
            await self._cache.delete(context_key(tenant_id, patient_ref, self._hash_key))
        except Exception as exc:  # noqa: BLE001
            log.warning("context.invalidate_failed", error_type=type(exc).__name__)
            metrics.degraded("cache", "invalidate_failed")
