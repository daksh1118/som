"""Speech-to-text client: OpenAI-compatible ``POST /v1/audio/transcriptions`` on a self-hosted
Whisper-class server (e.g. faster-whisper or whisper.cpp servers that expose this API).

The transcript only ever becomes *draft* orders through the normal extraction path, which the
doctor must confirm (principle 2a). Audio and transcripts are PHI: the client logs only sizes,
latency and outcome, and never stores either.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Final, Literal, Protocol

import httpx

from services.common.config import ASRSettings
from services.common.errors import DependencyUnavailableError, DomainError
from services.common.logs import get_logger

log = get_logger(__name__)

#: Formats browsers record (MediaRecorder) plus common file formats. Parameters
#: such as ``;codecs=opus`` are ignored.
AUDIO_TYPES: Final = frozenset(
    {"audio/webm", "audio/ogg", "audio/wav", "audio/x-wav", "audio/wave", "audio/mpeg", "audio/mp4", "audio/flac"}
)
_EXT: Final = {
    "audio/webm": "webm", "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
    "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/flac": "flac",
}

Language = Literal["en", "hi"]


class ASRUnavailableError(DependencyUnavailableError):
    """Dictation is disabled, or the speech server is unreachable, timed out or answered badly."""

    slug = "asr-unavailable"
    title = "Dictation unavailable"

    def __init__(self, detail: str) -> None:
        super().__init__("asr", detail)


class UnsupportedAudioError(DomainError):
    """The upload is not a supported audio format."""

    slug = "unsupported-audio"
    title = "Unsupported audio format"
    status = 415


class AudioTooLargeError(DomainError):
    """The upload is larger than ``asr.max_audio_bytes``."""

    slug = "audio-too-large"
    title = "Recording too long"
    status = 413


def media_type(content_type: str | None) -> str:
    """Normalised media type, or :class:`UnsupportedAudioError`."""
    base = (content_type or "").split(";", 1)[0].strip().lower()
    if base not in AUDIO_TYPES:
        raise UnsupportedAudioError("Send audio as webm, ogg, wav, mp3, m4a or flac.", accepted=sorted(AUDIO_TYPES))
    return base


class SpeechToText(Protocol):
    """Audio → transcript text. Raises :class:`ASRUnavailableError`."""

    async def transcribe(self, audio: bytes, content_type: str, language: Language | None) -> str:
        """One transcription."""
        ...


class WhisperClient:
    """Client for an OpenAI-compatible transcription server inside the hospital network."""

    def __init__(self, settings: ASRSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if settings.base_url is None:
            raise ValueError("ASR base_url is not configured")
        headers = {}
        if settings.api_key is not None:
            headers["Authorization"] = f"Bearer {settings.api_key.get_secret_value()}"
        self._s = settings
        self._http = httpx.AsyncClient(base_url=settings.base_url.rstrip("/"), headers=headers, transport=transport)

    async def aclose(self) -> None:
        """Close the pool."""
        await self._http.aclose()

    async def transcribe(self, audio: bytes, content_type: str, language: Language | None) -> str:
        """POST the audio; returns the transcript (temperature 0, vocabulary hint as prompt)."""
        data = {"model": self._s.model, "response_format": "json", "temperature": "0",
                "prompt": self._s.vocabulary_hint}
        if language is not None:  # None → auto-detect (Hinglish, mixed speech)
            data["language"] = language
        files = {"file": (f"dictation.{_EXT[content_type]}", audio, content_type)}
        t0 = time.perf_counter()
        try:
            resp = await asyncio.wait_for(
                self._http.post("/v1/audio/transcriptions", data=data, files=files), timeout=self._s.timeout_s
            )
        except TimeoutError as exc:
            log.warning("asr.timeout", timeout_s=self._s.timeout_s, audio_bytes=len(audio))
            raise ASRUnavailableError("Speech recognition timed out.") from exc
        except httpx.HTTPError as exc:
            log.warning("asr.transport_error", error_type=type(exc).__name__)
            raise ASRUnavailableError("Speech recognition unreachable.") from exc
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code != 200:
            log.warning("asr.error_status", status=resp.status_code, ms=ms)
            raise ASRUnavailableError(f"Speech recognition returned {resp.status_code}.")
        try:
            text = resp.json()["text"]
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("asr.unparseable", ms=ms)
            raise ASRUnavailableError("Speech recognition returned unparseable output.") from exc
        if not isinstance(text, str):
            raise ASRUnavailableError("Speech recognition returned unparseable output.")
        log.info("asr.ok", ms=ms, audio_bytes=len(audio), transcript_chars=len(text))
        return text.strip()


class ScriptedASR:
    """Test double: returns queued transcripts or raises queued exceptions; records requests."""

    def __init__(self, *outputs: str | Exception) -> None:
        self.outputs: deque[str | Exception] = deque(outputs)
        self.requests: list[tuple[int, str, Language | None]] = []

    async def transcribe(self, audio: bytes, content_type: str, language: Language | None) -> str:
        """Pop the next scripted transcript."""
        self.requests.append((len(audio), content_type, language))
        if not self.outputs:
            raise ASRUnavailableError("No scripted transcript left.")
        out = self.outputs.popleft()
        if isinstance(out, Exception):
            raise out
        return out
