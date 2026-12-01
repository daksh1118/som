"""Optional dictation: audio → self-hosted speech-to-text → the normal draft-order extraction.

Fail visibly (503, type instead) when off or down; drafts always need confirmation; audio and
transcripts never reach logs.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from services.agent_api.app import get_principal
from services.asr.client import ASRUnavailableError, ScriptedASR, WhisperClient
from services.common.auth import Role
from services.common.config import ASRSettings, Environment, Settings
from services.common.errors import ConfigurationError
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, build

URL = "/v1/extract/medication-orders/audio"
AUDIO = b"RIFF\x00\x00\x00\x00WAVEfmt fake-audio-bytes"
WAV = {"Content-Type": "audio/wav"}


@pytest.fixture
def env() -> Iterator[tuple[TestClient, object]]:
    client, state = build(FakeFHIR())
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with client:
        yield client, state


def test_dictation_returns_transcript_and_unconfirmed_drafts(env: tuple[TestClient, object]) -> None:
    client, state = env
    asr = ScriptedASR("Tab Synthamol 500 1-0-1 x 5 days")
    state.asr = asr  # type: ignore[attr-defined]
    r = client.post(URL + "?language=en", content=AUDIO, headers={"Content-Type": "audio/webm;codecs=opus"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["transcript"] == "Tab Synthamol 500 1-0-1 x 5 days"
    assert body["extraction"]["requires_confirmation"] is True
    assert [d["normalisation"]["product_id"] for d in body["extraction"]["drafts"]] == ["prd.synthamol-500"]
    assert asr.requests == [(len(AUDIO), "audio/webm", "en")]


def test_dictation_off_is_503_type_instead(env: tuple[TestClient, object]) -> None:
    client, _ = env
    r = client.post(URL, content=AUDIO, headers=WAV)
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"].endswith("asr-unavailable") and "Type the order" in r.json()["detail"]


def test_speech_server_down_is_503(env: tuple[TestClient, object]) -> None:
    client, state = env
    state.asr = ScriptedASR(ASRUnavailableError("Speech recognition timed out."))  # type: ignore[attr-defined]
    r = client.post(URL, content=AUDIO, headers=WAV)
    assert r.status_code == 503 and r.json()["dependency"] == "asr"


def test_rejects_bad_type_empty_too_large_and_silence(env: tuple[TestClient, object]) -> None:
    client, state = env
    state.asr = ScriptedASR("   ".strip())  # type: ignore[attr-defined]
    assert client.post(URL, content=AUDIO, headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post(URL, content=b"", headers=WAV).status_code == 422
    big = b"x" * (state.settings.asr.max_audio_bytes + 1)  # type: ignore[attr-defined]
    assert client.post(URL, content=big, headers=WAV).status_code == 413
    r = client.post(URL, content=AUDIO, headers=WAV)
    assert r.status_code == 422 and "No speech" in r.json()["detail"]


def test_requires_clinical_role(env: tuple[TestClient, object]) -> None:
    client, state = env
    state.asr = ScriptedASR("x")  # type: ignore[attr-defined]
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR.model_copy(  # type: ignore[attr-defined]
        update={"roles": frozenset({Role.ADMIN})})
    assert client.post(URL, content=AUDIO, headers=WAV).status_code == 403


# --- WhisperClient (OpenAI-compatible transcription server) ---

SETTINGS = ASRSettings(base_url="http://asr.test", model="whisper-test")


async def test_client_posts_multipart_and_never_logs_text(caplog: pytest.LogCaptureFixture) -> None:
    seen: dict[str, object] = {}

    def handle(req: httpx.Request) -> httpx.Response:
        seen["path"] = req.url.path
        seen["body"] = req.content
        return httpx.Response(200, json={"text": "  Synfarin 5mg OD ZZSECRETZZ "})

    client = WhisperClient(SETTINGS, httpx.MockTransport(handle))
    with caplog.at_level(logging.DEBUG):
        text = await client.transcribe(AUDIO, "audio/wav", "hi")
    await client.aclose()
    assert text == "Synfarin 5mg OD ZZSECRETZZ"
    body = seen["body"]
    assert isinstance(body, bytes)
    assert seen["path"] == "/v1/audio/transcriptions"
    assert b'name="language"\r\n\r\nhi' in body and b'filename="dictation.wav"' in body and AUDIO in body
    assert "ZZSECRETZZ" not in caplog.text


@pytest.mark.parametrize(
    ("response", "match"),
    [
        (httpx.Response(500), "returned 500"),
        (httpx.Response(200, json={"nope": 1}), "unparseable"),
        (httpx.Response(200, json={"text": 3}), "unparseable"),
        (httpx.Response(200, content=b"not json"), "unparseable"),
    ],
)
async def test_client_bad_answers_are_unavailable(response: httpx.Response, match: str) -> None:
    client = WhisperClient(SETTINGS, httpx.MockTransport(lambda _: response))
    with pytest.raises(ASRUnavailableError, match=match):
        await client.transcribe(AUDIO, "audio/wav", None)


async def test_client_transport_failure_and_timeout() -> None:
    def boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(ASRUnavailableError, match="unreachable"):
        await WhisperClient(SETTINGS, httpx.MockTransport(boom)).transcribe(AUDIO, "audio/wav", None)

    async def slow(_: httpx.Request) -> httpx.Response:
        import asyncio  # noqa: PLC0415

        await asyncio.sleep(1)
        return httpx.Response(200, json={"text": "x"})

    fast = SETTINGS.model_copy(update={"timeout_s": 0.05})
    with pytest.raises(ASRUnavailableError, match="timed out"):
        await WhisperClient(fast, httpx.MockTransport(slow)).transcribe(AUDIO, "audio/wav", None)


def test_production_refuses_unnamed_speech_model() -> None:
    s = Settings(environment=Environment.PRODUCTION, asr=ASRSettings(base_url="http://asr.internal"))
    with pytest.raises(ConfigurationError, match=r"asr\.model"):
        s.assert_safe_for_environment()


def test_ui_config_shows_the_record_button_only_when_enabled(env: tuple[TestClient, object]) -> None:
    client, state = env
    assert client.get("/v1/config/ui").json()["dictation"] is False
    state.asr = ScriptedASR()  # type: ignore[attr-defined]
    assert client.get("/v1/config/ui").json()["dictation"] is True
