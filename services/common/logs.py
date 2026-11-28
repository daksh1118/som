"""Structured, PHI-safe logging (structlog, JSON).

Defence in depth: code should never log PHI, but if it does, the processors here
1. pseudonymise known identifier keys (``patient_id``, ``patient_ref``, ``abha`` ...),
2. drop known PHI-bearing keys (names, addresses, free text, notes ...), and
3. scrub PHI-shaped values (ABHA numbers, Indian mobile numbers, emails) from strings.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping, MutableMapping
from typing import Any

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

from services.common.hashing import pseudonymise

#: Keys whose values are identifiers: replaced by a keyed pseudonym.
IDENTIFIER_KEYS: frozenset[str] = frozenset(
    {"patient_id", "patient_ref", "patient", "abha", "abha_id", "abha_number", "abha_address",
     "mrn", "subject", "beneficiary_id"}
)

#: Keys whose values are PHI or free text: removed entirely.
REDACTED_KEYS: frozenset[str] = frozenset(
    {"name", "patient_name", "given", "family", "birth_date", "birthdate", "dob", "address",
     "phone", "mobile", "email", "telecom", "note", "notes", "free_text", "transcript",
     "text", "comment", "prompt", "completion", "body", "payload", "authorization", "token",
     "password", "secret"}
)

REDACTED = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # ABHA number: 14 digits, often grouped 2-4-4-4.
    (re.compile(r"\b\d{2}-?\d{4}-?\d{4}-?\d{4}\b"), "[ABHA]"),
    # ABHA address: user@abdm / user@sbx
    (re.compile(r"\b[\w.]+@(abdm|sbx)\b", re.IGNORECASE), "[ABHA-ADDR]"),
    # Email
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "[EMAIL]"),
    # Indian mobile numbers (+91 / 0 prefix optional)
    (re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{9}(?!\d)"), "[PHONE]"),
)


def scrub_text(value: str) -> str:
    """Replace PHI-shaped substrings in ``value`` with placeholders."""
    for pattern, repl in _PATTERNS:
        value = pattern.sub(repl, value)
    return value


class PHIFilter:
    """structlog processor implementing the three PHI defences described above."""

    def __init__(self, hash_key: str) -> None:
        self._key = hash_key

    def _clean(self, key: str, value: Any) -> Any:  # noqa: ANN401
        lowered = key.lower()
        if lowered in REDACTED_KEYS:
            return REDACTED
        if lowered in IDENTIFIER_KEYS and value is not None:
            return "pid:" + pseudonymise(str(value), self._key)
        if isinstance(value, str):
            return scrub_text(value)
        if isinstance(value, Mapping):
            return {k: self._clean(str(k), v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean(key, v) for v in value]
        return value

    def __call__(self, _logger: WrappedLogger, _name: str, event_dict: EventDict) -> EventDict:
        """Clean every key in the event dict (the ``event`` message itself is scrubbed)."""
        cleaned: MutableMapping[str, Any] = {}
        for k, v in event_dict.items():
            cleaned[k] = scrub_text(v) if k == "event" and isinstance(v, str) else self._clean(k, v)
        return dict(cleaned)


def configure_logging(level: str, *, json_output: bool, hash_key: str) -> None:
    """Configure structlog + stdlib logging for the process.

    Args:
        level: Log level name.
        json_output: Emit JSON lines (production) or console-friendly output (local).
        hash_key: HMAC key for identifier pseudonymisation.
    """
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        PHIFilter(hash_key),
    ]
    renderer: Processor = (
        structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[*processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(level=level, stream=sys.stdout, format="%(message)s", force=True)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
