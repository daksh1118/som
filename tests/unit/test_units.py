from __future__ import annotations

from decimal import Decimal as D

import pytest

from services.normalizer.units import (
    Dimension,
    Quantity,
    UnsupportedUnitError,
    canonical_unit,
    convert,
    creatinine_mg_dl,
    dimension_of,
    is_count_unit,
    is_supported,
    to_base,
    to_days,
)


def q(v: str, u: str) -> Quantity:
    return Quantity(value=D(v), unit=u)


@pytest.mark.parametrize(("src", "base"), [
    (q("500", "mg"), q("0.5", "g")),
    (q("1", "kg"), q("1000", "g")),
    (q("250", "ug"), q("0.00025", "g")),
    (q("10", "mL"), q("0.01", "L")),
    (q("250", "mg/5.mL"), q("50", "g/L")),
    (q("2", "{tablet}"), q("2", "1")),
    (q("40", "meq"), q("0.04", "eq")),
    (q("100", "[iU]"), q("100", "[iU]")),
])
def test_to_base(src: Quantity, base: Quantity) -> None:
    out = to_base(src)
    assert out.unit == base.unit
    assert out.value == base.value


def test_convert_and_incompatible() -> None:
    assert convert(q("0.5", "g"), "mg").value == D(500)
    assert convert(q("50", "g/L"), "mg/mL").value == D(50)
    with pytest.raises(UnsupportedUnitError):
        convert(q("1", "mg"), "mL")


@pytest.mark.parametrize("bad", ["tsp", "mg/0.mL", "mg/x.mL", "furlong", "mg/furlong"])
def test_unsupported(bad: str) -> None:
    with pytest.raises(UnsupportedUnitError):
        to_base(q("1", bad))


@pytest.mark.parametrize(("alias", "canon"), [
    ("mcg", "ug"), ("µg", "ug"), ("ml", "mL"), ("IU", "[iU]"), ("µmol/L", "umol/L"), ("mcg/5.ml", "ug/5.mL"), ("mg", "mg"),
])
def test_aliases(alias: str, canon: str) -> None:
    assert canonical_unit(alias) == canon


def test_is_supported_requires_canonical() -> None:
    assert is_supported("mg/5.mL")
    assert is_supported("%")
    assert not is_supported("mcg")
    assert not is_supported("spoon")


def test_count_units_and_dimensions() -> None:
    assert is_count_unit("{tablet}")
    assert is_count_unit("1")
    assert not is_count_unit("{}")
    assert dimension_of("mg/mL") == (Dimension.MASS, Dimension.VOLUME)
    assert dimension_of("{capsule}") == (Dimension.COUNT, None)
    assert str(q("500.0", "mg")) == "500 mg"


@pytest.mark.parametrize(("value", "unit", "mg_dl"), [
    ("1.2", "mg/dL", "1.2"),
    ("12", "mg/L", "1.2"),
    ("88.4", "umol/L", "1"),
    ("221", "µmol/L", "2.5"),
    ("0.0884", "mmol/L", "1"),
])
def test_creatinine(value: str, unit: str, mg_dl: str) -> None:
    assert creatinine_mg_dl(q(value, canonical_unit(unit))) == D(mg_dl)


@pytest.mark.parametrize("unit", ["mg", "[iU]/L", "{tablet}"])
def test_creatinine_rejects_non_concentration(unit: str) -> None:
    with pytest.raises(UnsupportedUnitError):
        creatinine_mg_dl(q("1", unit))


@pytest.mark.parametrize(("value", "unit", "days"), [
    ("1", "d", "1"), ("8", "h", "0.3333333333333333333333333333"), ("90", "min", "0.0625"), ("1", "wk", "7"), ("12", "h", "0.5"),
])
def test_to_days(value: str, unit: str, days: str) -> None:
    assert to_days(q(value, unit)) == D(days)


def test_to_days_rejects_non_time() -> None:
    with pytest.raises(UnsupportedUnitError):
        to_days(q("1", "mg"))
