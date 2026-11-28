from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import Enum

import pytest
from pydantic import BaseModel

from services.common.hashing import canonical_json, content_hash, pseudonymise, sha256_hex, stable_mapping


class _Colour(Enum):
    RED = "red"


class _M(BaseModel):
    a: int
    b: str


def test_canonical_json_sorts_keys_and_strips_whitespace() -> None:
    assert canonical_json({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'


@pytest.mark.parametrize(("value", "expected"), [
    (Decimal("500"), '"500"'),
    (Decimal("500.0"), '"500"'),
    (Decimal("5E+2"), '"500"'),
    (Decimal("0.850"), '"0.85"'),
    (Decimal("-1.50"), '"-1.5"'),
])
def test_decimal_normalisation(value: Decimal, expected: str) -> None:
    assert canonical_json(value) == expected


def test_supported_types() -> None:
    aware = dt.datetime(2026, 1, 1, 5, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    out = canonical_json({
        "m": _M(a=1, b="x"), "e": _Colour.RED, "t": aware, "d": dt.date(2026, 1, 2),
        "s": {"b", "a"}, "tu": (1, 2),
    })
    assert '"t":"2026-01-01T00:00:00+00:00"' in out
    assert '"s":["a","b"]' in out
    assert '"e":"red"' in out
    assert '"m":{"a":1,"b":"x"}' in out
    assert '"d":"2026-01-02"' in out
    assert '"tu":[1,2]' in out


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        canonical_json(dt.datetime(2026, 1, 1))  # noqa: DTZ001


def test_unsupported_type_rejected() -> None:
    with pytest.raises(TypeError):
        canonical_json(object())


def test_nan_rejected() -> None:
    with pytest.raises(ValueError):
        canonical_json(float("nan"))


def test_unicode_preserved() -> None:
    assert canonical_json("SYNTHETIC — NOT FOR CLINICAL USE") == '"SYNTHETIC — NOT FOR CLINICAL USE"'


def test_hashes() -> None:
    assert sha256_hex("abc") == sha256_hex(b"abc")
    assert sha256_hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert content_hash({"a": 1, "b": 2}) == content_hash({"b": 2, "a": 1})


def test_pseudonymise_is_keyed_and_stable() -> None:
    a = pseudonymise("patient-123", "k1")
    assert a == pseudonymise("patient-123", "k1")
    assert a != pseudonymise("patient-123", "k2")
    assert len(a) == 16
    assert "123" not in a or a != "patient-123"


def test_stable_mapping() -> None:
    assert list(stable_mapping({"b": 1, "a": 2})) == ["a", "b"]
