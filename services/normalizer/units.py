"""UCUM unit handling for medication strengths, doses and lab values.

Supported codes are a deliberate, closed subset of UCUM. Anything else is rejected with
:class:`UnsupportedUnitError`, never guessed. All arithmetic uses ``Decimal`` so results
are exact for power-of-ten conversions and identical on every platform.

Base units (UCUM base or conventional base per dimension):

=============  ==========================  =========
dimension      accepted codes              base
=============  ==========================  =========
mass           kg g mg ug ng               g
volume         L dL mL                     L
amount         mol mmol umol               mol
equivalents    eq meq                      eq
activity       [iU]                        [iU]
count          1 and ``{annotation}``      1
time           s min h d wk mo a           d
ratio          ``<num>/<n.><den>``         base/base
=============  ==========================  =========
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Final

from pydantic import BaseModel, ConfigDict

from services.common.errors import ValidationFailedError


class UnsupportedUnitError(ValidationFailedError):
    """A unit outside the supported UCUM subset, or an impossible conversion."""

    slug = "unsupported-unit"
    title = "Unsupported unit"


class Dimension(StrEnum):
    """Physical dimension of a simple unit."""

    MASS = "mass"
    VOLUME = "volume"
    AMOUNT = "amount"
    EQUIVALENTS = "equivalents"
    ACTIVITY = "activity"
    COUNT = "count"
    TIME = "time"
    PERCENT = "percent"  # strength only (e.g. topical 1 %); never used in dose arithmetic


# code -> (dimension, factor to base, base code)
_SIMPLE: Final[dict[str, tuple[Dimension, Fraction, str]]] = {
    "kg": (Dimension.MASS, Fraction(1000), "g"),
    "g": (Dimension.MASS, Fraction(1), "g"),
    "mg": (Dimension.MASS, Fraction("0.001"), "g"),
    "ug": (Dimension.MASS, Fraction("0.000001"), "g"),
    "ng": (Dimension.MASS, Fraction("0.000000001"), "g"),
    "L": (Dimension.VOLUME, Fraction(1), "L"),
    "dL": (Dimension.VOLUME, Fraction("0.1"), "L"),
    "mL": (Dimension.VOLUME, Fraction("0.001"), "L"),
    "mol": (Dimension.AMOUNT, Fraction(1), "mol"),
    "mmol": (Dimension.AMOUNT, Fraction("0.001"), "mol"),
    "umol": (Dimension.AMOUNT, Fraction("0.000001"), "mol"),
    "eq": (Dimension.EQUIVALENTS, Fraction(1), "eq"),
    "meq": (Dimension.EQUIVALENTS, Fraction("0.001"), "eq"),
    "[iU]": (Dimension.ACTIVITY, Fraction(1), "[iU]"),
    "1": (Dimension.COUNT, Fraction(1), "1"),
    "%": (Dimension.PERCENT, Fraction(1), "%"),
    # UCUM definitions: mo = 1/12 a, a = 365.25 d (Julian year).
    "ms": (Dimension.TIME, Fraction(1, 86_400_000), "d"),
    "s": (Dimension.TIME, Fraction(1, 86400), "d"),
    "min": (Dimension.TIME, Fraction(1, 1440), "d"),
    "h": (Dimension.TIME, Fraction(1, 24), "d"),
    "d": (Dimension.TIME, Fraction(1), "d"),
    "wk": (Dimension.TIME, Fraction(7), "d"),
    "mo": (Dimension.TIME, Fraction("30.4375"), "d"),
    "a": (Dimension.TIME, Fraction("365.25"), "d"),
}

#: Display spellings seen in source systems that map unambiguously to a UCUM code.
_ALIASES: Final[dict[str, str]] = {
    "mcg": "ug", "µg": "ug", "μg": "ug", "gm": "g", "ml": "mL", "l": "L", "dl": "dL",
    "µmol": "umol", "μmol": "umol", "iu": "[iU]", "IU": "[iU]", "mEq": "meq",
}


def canonical_unit(code: str) -> str:
    """Return the canonical UCUM spelling of ``code`` (aliases resolved inside ratios too)."""
    code = code.strip()
    if "/" in code:
        num, _, den = code.partition("/")
        factor, dot, base = den.rpartition(".")
        den_c = f"{factor}.{canonical_unit(base)}" if dot and factor.isdigit() else canonical_unit(den)
        return f"{canonical_unit(num)}/{den_c}"
    return _ALIASES.get(code, code)


def is_count_unit(code: str) -> bool:
    """True for ``1`` and UCUM annotations such as ``{tablet}`` (unit-of-presentation counts)."""
    return code == "1" or (code.startswith("{") and code.endswith("}") and len(code) > 2)


class Quantity(BaseModel):
    """An exact quantity: ``value`` in UCUM ``unit``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Decimal
    unit: str

    def __str__(self) -> str:
        return f"{self.value.normalize():f} {self.unit}"


def _simple(code: str) -> tuple[Dimension, Fraction, str]:
    if is_count_unit(code):
        return _SIMPLE["1"]
    try:
        return _SIMPLE[code]
    except KeyError:
        raise UnsupportedUnitError("Unit is not in the supported UCUM subset.", unit=code) from None


def _parse(code: str) -> tuple[Dimension, Dimension | None, Fraction, str]:
    """(numerator dim, denominator dim | None, factor to base, base code)."""
    code = canonical_unit(code)
    if "/" not in code:
        dim, factor, base = _simple(code)
        return dim, None, factor, base
    num, _, den = code.partition("/")
    multiplier = Fraction(1)
    factor_txt, dot, den_unit = den.rpartition(".")
    if dot:
        if not factor_txt.isdigit() or int(factor_txt) == 0:
            raise UnsupportedUnitError("Malformed ratio unit.", unit=code)
        multiplier = Fraction(int(factor_txt))
        den = den_unit
    n_dim, n_factor, n_base = _simple(num)
    d_dim, d_factor, d_base = _simple(den)
    return n_dim, d_dim, n_factor / (d_factor * multiplier), f"{n_base}/{d_base}"


def is_supported(code: str) -> bool:
    """True if ``code`` is canonical UCUM within the supported subset (aliases are not accepted)."""
    if canonical_unit(code) != code:
        return False
    try:
        _parse(code)
    except UnsupportedUnitError:
        return False
    return True


def dimension_of(code: str) -> tuple[Dimension, Dimension | None]:
    """(numerator dimension, denominator dimension or None for simple units)."""
    n, d, _, _ = _parse(code)
    return n, d


def _dec(f: Fraction) -> Decimal:
    """Exact Fraction → Decimal (one rounding at context precision, only if non-terminating)."""
    return Decimal(f.numerator) / Decimal(f.denominator)


def to_base(q: Quantity) -> Quantity:
    """Convert to the base unit of its dimension (e.g. 250 mg/5.mL → 50 g/L)."""
    _, _, factor, base = _parse(q.unit)
    return Quantity(value=_dec(Fraction(q.value) * factor), unit=base)


def convert(q: Quantity, target: str) -> Quantity:
    """Convert ``q`` to ``target`` (same dimensions required).

    Raises:
        UnsupportedUnitError: unknown unit or incompatible dimensions.
    """
    src = _parse(q.unit)
    dst = _parse(target)
    if src[:2] != dst[:2]:
        raise UnsupportedUnitError("Incompatible units.", unit=q.unit, target=target)
    return Quantity(value=_dec(Fraction(q.value) * src[2] / dst[2]), unit=canonical_unit(target))


# ----------------------------------------------------------------------------- creatinine

#: Serum creatinine µmol/L → mg/dL divisor (specification §C05: "µmol/L ÷ 88.4 = mg/dL";
#: derived from creatinine molar mass 113.12 g/mol).
CREATININE_UMOL_PER_MG_DL: Final = Decimal("88.4")


def creatinine_mg_dl(q: Quantity) -> Decimal:
    """Serum creatinine in mg/dL from a mass or molar concentration.

    Raises:
        UnsupportedUnitError: if ``q`` is not a mass/volume or amount/volume concentration.
    """
    n_dim, d_dim = dimension_of(q.unit)
    if d_dim is not Dimension.VOLUME:
        raise UnsupportedUnitError("Creatinine must be a concentration.", unit=q.unit)
    if n_dim is Dimension.MASS:
        return convert(q, "mg/dL").value
    if n_dim is Dimension.AMOUNT:
        return convert(q, "umol/L").value / CREATININE_UMOL_PER_MG_DL
    raise UnsupportedUnitError("Creatinine must be a mass or molar concentration.", unit=q.unit)


def days_exact(q: Quantity) -> Fraction:
    """Duration in days as an exact fraction (so "every 8 h" is exactly 3 per day)."""
    dim, den, factor, _ = _parse(q.unit)
    if dim is not Dimension.TIME or den is not None:
        raise UnsupportedUnitError("Not a time unit.", unit=q.unit)
    return Fraction(q.value) * factor


def to_days(q: Quantity) -> Decimal:
    """Duration in days (UCUM time units)."""
    return _dec(days_exact(q))
