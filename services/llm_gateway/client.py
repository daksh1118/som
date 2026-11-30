"""LLM transport: OpenAI-compatible chat completions on a self-hosted vLLM, with JSON-schema
guided decoding, temperature 0 and hard timeouts.

The client never logs prompts or completions, only sizes, latency and outcome
(principle 5 / coding standard "no PHI in logs").
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any, Protocol

import httpx

from services.common.config import LLMSettings
from services.common.errors import DependencyUnavailableError
from services.common.logs import get_logger

log = get_logger(__name__)


class LLMUnavailableError(DependencyUnavailableError):
    """The LLM is disabled, unreachable, timed out, or returned unparseable output."""

    slug = "llm-unavailable"
    title = "Language model unavailable"

    def __init__(self, detail: str) -> None:
        super().__init__("llm", detail)


class LLMClient(Protocol):
    """Returns a JSON object conforming (by guided decoding) to ``schema``."""

    async def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], timeout_s: float, max_tokens: int, task: str
    ) -> dict[str, Any]:
        """One completion. Raises :class:`LLMUnavailableError`."""
        ...


class OpenAICompatibleClient:
    """vLLM OpenAI-compatible server client."""

    def __init__(self, settings: LLMSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if settings.base_url is None:
            raise ValueError("LLM base_url is not configured")
        headers = {}
        if settings.api_key is not None:
            headers["Authorization"] = f"Bearer {settings.api_key.get_secret_value()}"
        self._s = settings
        self._http = httpx.AsyncClient(base_url=settings.base_url.rstrip("/"), headers=headers, transport=transport)

    async def aclose(self) -> None:
        """Close the pool."""
        await self._http.aclose()

    async def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], timeout_s: float, max_tokens: int, task: str
    ) -> dict[str, Any]:
        """POST /v1/chat/completions (temperature 0, schema-guided)."""
        body: dict[str, Any] = {
            "model": self._s.model,
            "temperature": 0,
            "top_p": 1,
            "max_tokens": max_tokens,
            "seed": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self._s.guided_decoding == "guided_json":
            body["guided_json"] = schema
        else:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": task, "schema": schema, "strict": True},
            }
        t0 = time.perf_counter()
        try:
            resp = await asyncio.wait_for(self._http.post("/v1/chat/completions", json=body), timeout=timeout_s)
        except TimeoutError as exc:
            log.warning("llm.timeout", task=task, timeout_s=timeout_s)
            raise LLMUnavailableError("Language model timed out.") from exc
        except httpx.HTTPError as exc:
            log.warning("llm.transport_error", task=task, error_type=type(exc).__name__)
            raise LLMUnavailableError("Language model unreachable.") from exc
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code != 200:
            log.warning("llm.error_status", task=task, status=resp.status_code, ms=ms)
            raise LLMUnavailableError(f"Language model returned {resp.status_code}.")
        try:
            content = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            log.warning("llm.unparseable", task=task, ms=ms)
            raise LLMUnavailableError("Language model returned unparseable output.") from exc
        if not isinstance(parsed, dict):
            raise LLMUnavailableError("Language model output is not a JSON object.")
        log.info("llm.ok", task=task, ms=ms, prompt_chars=len(system) + len(user), output_chars=len(content))
        return parsed


class ScriptedLLM:
    """Test double: returns queued outputs (dict) or raises queued exceptions; records requests."""

    def __init__(self, *outputs: dict[str, Any] | Exception, delay_s: float = 0.0) -> None:
        self.outputs: deque[dict[str, Any] | Exception] = deque(outputs)
        self.requests: list[dict[str, Any]] = []
        self.delay_s = delay_s

    async def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], timeout_s: float, max_tokens: int, task: str
    ) -> dict[str, Any]:
        """Pop the next scripted output."""
        self.requests.append({"system": system, "user": user, "schema": schema, "task": task})
        if self.delay_s:
            try:
                await asyncio.wait_for(asyncio.sleep(self.delay_s), timeout=timeout_s)
            except TimeoutError as exc:
                raise LLMUnavailableError("Language model timed out.") from exc
        if not self.outputs:
            raise LLMUnavailableError("No scripted output left.")
        out = self.outputs.popleft()
        if isinstance(out, Exception):
            raise out
        return out
