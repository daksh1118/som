"""Canonical serialisation and hashing.

Reproducibility (design principle 4) depends on hashing the *same* bytes for the same
logical content, so every hash in the system goes through :func:`canonical_json`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
from collections.abc import Mapping
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel


def _default(obj: object) -> Any:  # noqa: ANN401 (json hook)
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="python")
    if isinstance(obj, Decimal):
        # Normalise so that Decimal("1.0") and Decimal("1.00") hash identically.
        normalised = obj.normalize()
        return format(normalised, "f") if normalised == normalised.to_integral() else str(normalised)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, dt.datetime):
        if obj.tzinfo is None:
            raise ValueError("naive datetimes are not allowed in canonical JSON")
        return obj.astimezone(dt.UTC).isoformat()
    if isinstance(obj, dt.date):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=canonical_json)
    if isinstance(obj, tuple):
        return list(obj)
    raise TypeError(f"not canonically serialisable: {type(obj).__name__}")


def canonical_json(value: object) -> str:
    """Serialise ``value`` to deterministic JSON (sorted keys, no whitespace, UTF-8).

    Decimals are rendered as strings in normalised form; datetimes must be tz-aware and
    are rendered in UTC.
    """
    return json.dumps(
        value,
        default=_default,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(data: str | bytes) -> str:
    """Return the lowercase hex SHA-256 of ``data`` (strings are UTF-8 encoded)."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def content_hash(value: object) -> str:
    """SHA-256 of the canonical JSON form of ``value``."""
    return sha256_hex(canonical_json(value))


def pseudonymise(identifier: str, key: str) -> str:
    """Keyed, irreversible pseudonym for an identifier (patient id, ABHA, MRN).

    Used for telemetry only. HMAC-SHA256 truncated to 16 hex chars: enough to correlate
    log lines, useless for re-identification without the key.
    """
    return hmac.new(key.encode("utf-8"), identifier.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def stable_mapping(items: Mapping[str, object]) -> dict[str, object]:
    """Return a plain dict with keys sorted (helper for canonical dumps)."""
    return {k: items[k] for k in sorted(items)}
