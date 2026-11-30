"""SNOMED CT subsumption for patient conditions via a FHIR terminology server (S4).

Each SNOMED condition code is expanded to its ancestors with
``ValueSet/$expand?url=http://snomed.info/sct?fhir_vs=ecl/>>{code}`` (Snowstorm and other FHIR
terminology servers). The ancestors are copied onto the engine input
(:class:`~services.rule_engine.inputs.Condition`), so a KB rule on a broader concept matches a
more specific recorded condition, and the result stays reproducible from the input hash.

Degradation (specification §Graceful degradation, "terminology down → cached maps + warning"):

* Fresh cached map (younger than ``refresh_s``) → used without calling the server.
* Server down or slow, cached map present (up to ``cache_ttl_s`` old) → cached map used,
  ``hierarchy=cached``, and a warning banner.
* Server down, nothing cached → ``hierarchy=unavailable``: exact matching only. The checks
  that use conditions report PARTIAL with a reason.
* Not configured (``base_url`` None) → conditions are returned unchanged (exact matching).

SNOMED concept ids are validated as SCTIDs (digits only) before they reach the ECL
expression. Logs carry counts and error types only.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import httpx

from services.common.config import TerminologySettings
from services.common.errors import DependencyUnavailableError
from services.common.logs import get_logger
from services.context.cache import Cache
from services.rule_engine.inputs import Condition, Hierarchy, PatientContext

log = get_logger(__name__)

SNOMED = "http://snomed.info/sct"
_SCTID = re.compile(r"^[1-9]\d{5,17}$")
_MEMORY_MAX = 50_000

BANNER_TERMINOLOGY_CACHED = (
    "Terminology service unavailable — cached SNOMED code maps were used for condition matching."
)
BANNER_TERMINOLOGY_DOWN = (
    "Terminology service unavailable — some conditions were matched by exact code only; see the check list."
)


class TerminologyUnavailableError(DependencyUnavailableError):
    """Terminology server unreachable, timed out or returned an error."""

    slug = "terminology-unavailable"
    title = "Terminology service unavailable"

    def __init__(self, detail: str) -> None:
        super().__init__("terminology", detail)


def is_sctid(code: str) -> bool:
    """True for a syntactically valid SNOMED CT identifier (6–18 digits, no leading zero)."""
    return bool(_SCTID.match(code))


class TerminologyClient:
    """FHIR R4 terminology operations over httpx (one operation: SNOMED ancestors)."""

    def __init__(self, settings: TerminologySettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if settings.base_url is None:
            raise ValueError("terminology.base_url is not configured")
        headers = {"Accept": "application/fhir+json"}
        if settings.bearer_token is not None:
            headers["Authorization"] = f"Bearer {settings.bearer_token.get_secret_value()}"
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=settings.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(settings.budget_s),
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def ancestors(self, code: str) -> tuple[str, ...]:
        """Proper ancestors (supertypes) of a SNOMED concept, sorted.

        Raises:
            ValueError: ``code`` is not an SCTID.
            TerminologyUnavailableError: on any transport or server failure.
        """
        if not is_sctid(code):
            raise ValueError("not a SNOMED CT identifier")
        params = {"url": f"{SNOMED}?fhir_vs=ecl/>>{code}", "count": "1000"}
        if self._settings.snomed_version:
            params["system-version"] = self._settings.snomed_version
        try:
            resp = await self._http.get("ValueSet/$expand", params=params)
        except httpx.HTTPError as exc:
            raise TerminologyUnavailableError(f"Terminology request failed ({type(exc).__name__}).") from exc
        if resp.status_code != httpx.codes.OK:
            raise TerminologyUnavailableError(f"Terminology server returned HTTP {resp.status_code}.")
        try:
            contains = resp.json().get("expansion", {}).get("contains", [])
            codes = {str(c["code"]) for c in contains if c.get("system", SNOMED) == SNOMED}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise TerminologyUnavailableError("Terminology server returned an unreadable expansion.") from exc
        if code not in codes:
            # ">>" always includes the concept itself; its absence means an unknown concept or a bad
            # expansion. Treat it as unavailable rather than as "no ancestors".
            raise TerminologyUnavailableError("Concept not found in the terminology server's SNOMED edition.")
        codes.discard(code)
        return tuple(sorted(codes))


@dataclass(frozen=True, slots=True)
class _Entry:
    ancestors: tuple[str, ...]
    fetched_at: float

    def dump(self) -> str:
        return json.dumps({"a": list(self.ancestors), "t": self.fetched_at})

    @classmethod
    def load(cls, text: str) -> _Entry:
        d = json.loads(text)
        return cls(tuple(str(x) for x in d["a"]), float(d["t"]))


@dataclass(frozen=True, slots=True)
class Expansion:
    """Conditions with hierarchy data, plus banners for the response."""

    patient: PatientContext
    banners: tuple[str, ...] = ()
    outcome: str = "not_used"


class TerminologyService:
    """Adds SNOMED ancestors to a patient's conditions, with a two-level cache (process + shared)."""

    def __init__(
        self,
        client: TerminologyClient | None,
        cache: Cache,
        settings: TerminologySettings,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._cache = cache
        self._settings = settings
        self._clock = clock
        self._memory: OrderedDict[str, _Entry] = OrderedDict()

    @property
    def enabled(self) -> bool:
        """True when a terminology server is configured."""
        return self._client is not None

    @staticmethod
    def _key(code: str) -> str:
        return f"term:snomed:anc:{code}"

    async def _cached(self, code: str) -> _Entry | None:
        entry = self._memory.get(code)
        if entry is None:
            try:
                raw = await self._cache.get(self._key(code))
            except Exception as exc:  # noqa: BLE001 (cache outage must not fail the check)
                log.warning("terminology.cache_unavailable", error_type=type(exc).__name__)
                raw = None
            if raw is not None:
                try:
                    entry = _Entry.load(raw)
                except (ValueError, KeyError, TypeError):
                    entry = None
        if entry is not None and self._clock() - entry.fetched_at > self._settings.cache_ttl_s:
            return None
        return entry

    async def _remember(self, code: str, entry: _Entry) -> None:
        self._memory[code] = entry
        self._memory.move_to_end(code)
        while len(self._memory) > _MEMORY_MAX:
            self._memory.popitem(last=False)
        try:
            await self._cache.set(self._key(code), entry.dump(), self._settings.cache_ttl_s)
        except Exception as exc:  # noqa: BLE001
            log.warning("terminology.cache_write_failed", error_type=type(exc).__name__)

    async def _resolve(self, codes: Iterable[str]) -> dict[str, tuple[tuple[str, ...], Hierarchy]]:
        client = self._client
        if client is None:  # pragma: no cover (guarded by expand)
            raise RuntimeError("terminology client not configured")
        out: dict[str, tuple[tuple[str, ...], Hierarchy]] = {}
        stale: dict[str, _Entry | None] = {}
        now = self._clock()
        for code in codes:
            entry = await self._cached(code)
            if entry is not None and now - entry.fetched_at <= self._settings.refresh_s:
                out[code] = (entry.ancestors, Hierarchy.EXPANDED)
            else:
                stale[code] = entry
        if not stale:
            return out

        async def fetch(code: str) -> tuple[str, tuple[str, ...] | BaseException]:
            try:
                return code, await client.ancestors(code)
            except TerminologyUnavailableError as exc:
                return code, exc

        try:
            fetched = await asyncio.wait_for(
                asyncio.gather(*(fetch(c) for c in stale)), timeout=self._settings.budget_s
            )
        except TimeoutError:
            fetched = [(c, TerminologyUnavailableError("budget exceeded")) for c in stale]
        failures: list[str] = []
        for code, res in fetched:
            if isinstance(res, tuple):
                entry = _Entry(res, self._clock())
                await self._remember(code, entry)
                out[code] = (res, Hierarchy.EXPANDED)
                continue
            failures.append(type(res).__name__)
            previous = stale[code]
            out[code] = (previous.ancestors, Hierarchy.CACHED) if previous else ((), Hierarchy.UNAVAILABLE)
        if failures:
            log.warning("terminology.unavailable", codes=len(failures), error_type=failures[0])
        return out

    async def expand(self, patient: PatientContext) -> Expansion:
        """Return ``patient`` with SNOMED ancestors on each SNOMED condition, plus banners."""
        if self._client is None or not patient.conditions:
            return Expansion(patient)
        codes = list(dict.fromkeys(c.code for c in patient.conditions if c.system == SNOMED and is_sctid(c.code)))
        resolved = await self._resolve(codes[: self._settings.max_codes])
        conditions: list[Condition] = []
        for c in patient.conditions:
            if c.system != SNOMED:
                conditions.append(c)
                continue
            anc, how = resolved.get(c.code, ((), Hierarchy.UNAVAILABLE))
            conditions.append(c.model_copy(update={"ancestors": anc, "hierarchy": how}))
        states = {c.hierarchy for c in conditions if c.system == SNOMED}
        banners: list[str] = []
        if Hierarchy.CACHED in states:
            banners.append(BANNER_TERMINOLOGY_CACHED)
        if Hierarchy.UNAVAILABLE in states:
            banners.append(BANNER_TERMINOLOGY_DOWN)
        outcome = (
            "unavailable" if Hierarchy.UNAVAILABLE in states else "cached" if Hierarchy.CACHED in states else "expanded"
        )
        return Expansion(patient.model_copy(update={"conditions": tuple(conditions)}), tuple(banners), outcome)
