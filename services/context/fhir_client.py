"""Async FHIR R4 REST client (read-only search/read for patient context).

* Every failure becomes :class:`FHIRUnavailableError` (a ``DependencyUnavailableError``).
  The caller degrades, and the failure never turns into an empty "nothing found" result.
* Retries (tenacity) only for transport errors and 5xx/429, at most 2 attempts with short
  backoff, so the call fits the synchronous budget.
* Paging follows ``Bundle.link[next]`` up to ``max_pages``. Hitting the cap is reported
  as ``truncated`` so callers can surface incomplete history.
* Logs carry resource types and status codes only, never query values or bodies.
* Sign-in: SMART Backend Services (``fhir.smart``, see ``smart_auth``) or a fixed bearer token.
  A failed sign-in is a ``FHIRUnavailableError`` like any other outage.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

from services.common.config import FHIRSettings
from services.common.errors import DependencyUnavailableError
from services.common.logs import get_logger
from services.context.smart_auth import SMARTAuthError, SMARTBackendAuth

log = get_logger(__name__)

FHIR_JSON = "application/fhir+json"
Resource = dict[str, Any]


class FHIRUnavailableError(DependencyUnavailableError):
    """FHIR server unreachable, timed out or returned an error."""

    slug = "fhir-unavailable"
    title = "Patient history unavailable"

    def __init__(self, detail: str) -> None:
        super().__init__("fhir", detail)


class _RetryableStatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Matched resources plus ``_include``-d resources keyed by ``Type/id``."""

    resources: tuple[Resource, ...]
    included: Mapping[str, Resource] = field(default_factory=dict)
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class BatchEntry:
    """One answer in a batch response: HTTP status and the resource (``None`` if absent)."""

    status: int
    resource: Resource | None


def _unavailable(exc: httpx.HTTPError) -> FHIRUnavailableError:
    if isinstance(exc, SMARTAuthError):
        log.warning("fhir.sign_in_failed")
        return FHIRUnavailableError("Could not sign in to the FHIR server.")
    log.warning("fhir.transport_error", error_type=type(exc).__name__)
    return FHIRUnavailableError("FHIR server unreachable or timed out.")


def _retryable(exc: BaseException) -> bool:
    return isinstance(exc, (httpx.TransportError, _RetryableStatusError))


class FHIRClient:
    """Minimal FHIR R4 client over httpx."""

    def __init__(
        self,
        settings: FHIRSettings,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        require_https: bool = False,
    ) -> None:
        headers = {"Accept": FHIR_JSON}
        self._auth: SMARTBackendAuth | None = None
        if settings.smart.client_id is not None:
            self._auth = SMARTBackendAuth(settings.smart, settings.base_url, require_https=require_https,
                                          transport=transport)
        elif settings.bearer_token is not None:
            headers["Authorization"] = f"Bearer {settings.bearer_token.get_secret_value()}"
        self._settings = settings
        self._http = httpx.AsyncClient(
            base_url=settings.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(settings.request_timeout_s),
            transport=transport,
            auth=self._auth,
        )

    async def aclose(self) -> None:
        """Close the connection pools."""
        await self._http.aclose()
        if self._auth is not None:
            await self._auth.aclose()

    async def _get(self, url: str, params: Mapping[str, str] | None = None) -> Resource:
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(2),
                wait=wait_exponential(multiplier=0.05, max=0.2),
                retry=retry_if_exception(_retryable),
                reraise=True,
            ):
                with attempt:
                    resp = await self._http.get(url, params=params)
                    if resp.status_code >= 500 or resp.status_code == 429:
                        raise _RetryableStatusError(resp.status_code)  # noqa: TRY301 (drives tenacity)
        except _RetryableStatusError as exc:
            log.warning(
                "fhir.error_status", status=exc.status, resource=url.split("?", maxsplit=1)[0].split("/", maxsplit=1)[0]
            )
            raise FHIRUnavailableError(f"FHIR server returned {exc.status}.") from exc
        except httpx.HTTPError as exc:
            raise _unavailable(exc) from exc
        if resp.status_code == 404:
            raise FHIRNotFoundError(url.split("/", maxsplit=1)[0])
        if resp.status_code >= 400:
            raise FHIRUnavailableError(f"FHIR server rejected the request ({resp.status_code}).")
        try:
            body: Resource = resp.json()
        except ValueError as exc:
            raise FHIRUnavailableError("FHIR server returned invalid JSON.") from exc
        return body

    async def read(self, resource_type: str, resource_id: str) -> Resource:
        """``GET [base]/Type/id``.

        Raises:
            FHIRNotFoundError: 404.
            FHIRUnavailableError: anything else that is not a resource.
        """
        return await self._get(f"{resource_type}/{resource_id}")

    def search_query(self, params: Mapping[str, str]) -> dict[str, str]:
        """Search parameters as sent (adds the page size)."""
        return {**params, "_count": str(self._settings.page_size)}

    async def search(self, resource_type: str, params: Mapping[str, str]) -> SearchResult:
        """Search with paging. ``search``-mode entries are results, ``include``-mode entries are returned separately."""
        bundle = await self._get(resource_type, self.search_query(params))
        return await self.collect(resource_type, bundle)

    async def collect(self, resource_type: str, first_page: Resource) -> SearchResult:
        """Results from a first search page, following ``next`` links (up to ``max_pages`` pages)."""
        resources: list[Resource] = []
        included: dict[str, Resource] = {}
        bundle: Resource | None = first_page
        pages = 0
        while bundle is not None:
            pages += 1
            if bundle.get("resourceType") != "Bundle":
                raise FHIRUnavailableError("FHIR search did not return a Bundle.")
            for entry in bundle.get("entry", []) or []:
                res = entry.get("resource")
                if not isinstance(res, dict):
                    continue
                if (entry.get("search") or {}).get("mode") == "include":
                    included[f"{res.get('resourceType')}/{res.get('id')}"] = res
                else:
                    resources.append(res)
            url = next((ln.get("url") for ln in bundle.get("link", []) or [] if ln.get("relation") == "next"), None)
            if url is None:
                break
            if pages >= self._settings.max_pages:
                log.warning("fhir.search_truncated", resource=resource_type, pages=pages)
                return SearchResult(tuple(resources), included, truncated=True)
            bundle = await self._get(url)  # the next link carries its own query
        return SearchResult(tuple(resources), included)

    async def batch(self, requests: Sequence[str]) -> list[BatchEntry]:
        """One FHIR ``batch`` of GET requests (relative URLs, already encoded), answers in request order.

        Raises:
            BatchUnsupportedError: the server rejected batch requests (400/404/405/501): use single requests.
            FHIRUnavailableError: transport failure, 5xx, or a malformed batch response.
        """
        bundle = {
            "resourceType": "Bundle",
            "type": "batch",
            "entry": [{"request": {"method": "GET", "url": url}} for url in requests],
        }
        try:
            resp = await self._http.post("", json=bundle, headers={"Content-Type": FHIR_JSON})
        except httpx.HTTPError as exc:
            raise _unavailable(exc) from exc
        if resp.status_code in {400, 404, 405, 501}:
            raise BatchUnsupportedError(f"FHIR server rejected a batch request ({resp.status_code}).")
        if resp.status_code >= 300:
            raise FHIRUnavailableError(f"FHIR batch failed ({resp.status_code}).")
        try:
            body: Resource = resp.json()
        except ValueError as exc:
            raise FHIRUnavailableError("FHIR server returned invalid JSON.") from exc
        entries = body.get("entry") or []
        if body.get("type") != "batch-response" or len(entries) != len(requests):
            raise FHIRUnavailableError("FHIR batch response does not match the request.")
        out: list[BatchEntry] = []
        for e in entries:
            status_text = str((e.get("response") or {}).get("status", "0")).split(" ", 1)[0]
            status = int(status_text) if status_text.isdigit() else 0
            res = e.get("resource")
            out.append(BatchEntry(status, res if isinstance(res, dict) else None))
        return out

    @staticmethod
    def search_url(resource_type: str, query: Mapping[str, str]) -> str:
        """Relative search URL for a batch entry."""
        return f"{resource_type}?{urlencode(query)}"

    async def capability(self) -> bool:
        """True if ``/metadata`` answers (readiness probe)."""
        try:
            body = await self._get("metadata")
        except DependencyUnavailableError:
            return False
        return body.get("resourceType") == "CapabilityStatement"

    async def post_bundle(self, bundle: Resource) -> Resource:
        """POST a transaction Bundle to the base (used by the outbox sender)."""
        try:
            resp = await self._http.post("", json=bundle, headers={"Content-Type": FHIR_JSON})
        except httpx.HTTPError as exc:
            raise _unavailable(exc) from exc
        if resp.status_code >= 300:
            raise FHIRUnavailableError(f"FHIR transaction rejected ({resp.status_code}).")
        result: Resource = resp.json()
        return result


class FHIRNotFoundError(FHIRUnavailableError):
    """The requested resource does not exist."""

    slug = "fhir-not-found"
    title = "FHIR resource not found"
    status = 404

    def __init__(self, resource_type: str) -> None:
        super().__init__(f"{resource_type} not found on the FHIR server.")


class BatchUnsupportedError(FHIRUnavailableError):
    """The FHIR server does not accept ``batch`` Bundles (callers fall back to single requests)."""

    slug = "fhir-batch-unsupported"
