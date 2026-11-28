"""Renal-function estimates used by C05 (pure, exact, platform-independent).

Both formulas are computed in ``Decimal`` (non-integer powers via ``exp(y·ln x)`` at
28-digit precision) and rounded half-even to 0.1 for reporting **and** for comparison
with KB rule bounds, so the number a clinician sees is the number the rule was tested
against.

Coefficients are those given in the specification (§C05):

* Cockcroft–Gault creatinine clearance (mL/min)::

      CrCl = ((140 − age) × weight_kg) / (72 × SCr_mg_dL)   × 0.85 if female

* CKD-EPI 2021 race-free eGFR (mL/min/1.73 m²)::

      eGFR = 142 × min(SCr/κ, 1)^α × max(SCr/κ, 1)^(−1.200) × 0.9938^age × 1.012 [if female]
      κ = 0.7 (F) / 0.9 (M);  α = −0.241 (F) / −0.302 (M)
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Final

from services.rule_engine.inputs import Sex

_TENTH: Final = Decimal("0.1")

# Cockcroft–Gault
_CG_AGE_OFFSET: Final = Decimal(140)
_CG_DIVISOR: Final = Decimal(72)
_CG_FEMALE: Final = Decimal("0.85")

# CKD-EPI 2021
_EPI_K: Final = Decimal(142)
_EPI_KAPPA: Final = {Sex.FEMALE: Decimal("0.7"), Sex.MALE: Decimal("0.9")}
_EPI_ALPHA: Final = {Sex.FEMALE: Decimal("-0.241"), Sex.MALE: Decimal("-0.302")}
_EPI_HIGH_EXP: Final = Decimal("-1.200")
_EPI_AGE_BASE: Final = Decimal("0.9938")
_EPI_FEMALE: Final = Decimal("1.012")


class RenalInputError(ValueError):
    """Inputs outside the domain of the formula (non-positive creatinine, sex not M/F...)."""


def _pow(base: Decimal, exponent: Decimal) -> Decimal:
    if base == 1:
        return Decimal(1)
    return (exponent * base.ln()).exp()


def _round(v: Decimal) -> Decimal:
    return v.quantize(_TENTH, rounding=ROUND_HALF_EVEN)


def _require_sex(sex: Sex) -> None:
    if sex not in (Sex.MALE, Sex.FEMALE):
        raise RenalInputError("formula requires sex male or female")


def cockcroft_gault(age_years: Decimal, weight_kg: Decimal, scr_mg_dl: Decimal, sex: Sex) -> Decimal:
    """Creatinine clearance in mL/min (actual body weight), rounded to 0.1.

    Raises:
        RenalInputError: SCr ≤ 0, weight ≤ 0, age ≥ 140, or sex not male/female.
    """
    _require_sex(sex)
    if scr_mg_dl <= 0 or weight_kg <= 0 or age_years >= _CG_AGE_OFFSET:
        raise RenalInputError("Cockcroft-Gault inputs out of range")
    with localcontext() as c:
        c.prec = 28
        crcl = ((_CG_AGE_OFFSET - age_years) * weight_kg) / (_CG_DIVISOR * scr_mg_dl)
        if sex is Sex.FEMALE:
            crcl *= _CG_FEMALE
        return _round(crcl)


def ckd_epi_2021(scr_mg_dl: Decimal, age_years: Decimal, sex: Sex) -> Decimal:
    """eGFR in mL/min/1.73 m² (CKD-EPI 2021, race-free), rounded to 0.1.

    Raises:
        RenalInputError: SCr ≤ 0 or sex not male/female.
    """
    _require_sex(sex)
    if scr_mg_dl <= 0:
        raise RenalInputError("creatinine must be positive")
    with localcontext() as c:
        c.prec = 28
        ratio = scr_mg_dl / _EPI_KAPPA[sex]
        egfr = (_EPI_K
                * _pow(min(ratio, Decimal(1)), _EPI_ALPHA[sex])
                * _pow(max(ratio, Decimal(1)), _EPI_HIGH_EXP)
                * _pow(_EPI_AGE_BASE, age_years))
        if sex is Sex.FEMALE:
            egfr *= _EPI_FEMALE
        return _round(egfr)
