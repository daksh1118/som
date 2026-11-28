"""Formula tests against values computed by hand from the published equations."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from services.rule_engine.inputs import Sex
from services.rule_engine.renal_function import RenalInputError, ckd_epi_2021, cockcroft_gault


@pytest.mark.parametrize(("scr", "age", "sex", "expected"), [
    # Hand calculation: 142 × (1.0/0.7)^-1.2 × 0.9938^50 × 1.012
    ("1.0", 50, Sex.FEMALE, "68.6"),
    # 142 × (1.0/0.9)^-1.2 × 0.9938^50
    ("1.0", 50, Sex.MALE, "91.7"),
    # Below κ: 142 × (0.6/0.7)^-0.241 [1.03785] × 0.9938^40 [0.77978] × 1.012 = 116.30
    ("0.6", 40, Sex.FEMALE, "116.3"),
    # Exactly κ: 142 × 1 × 1 × 0.9938^60 [0.68858] = 97.78
    ("0.9", 60, Sex.MALE, "97.8"),
])
def test_ckd_epi_2021_reference_values(scr: str, age: int, sex: Sex, expected: str) -> None:
    assert ckd_epi_2021(D(scr), D(age), sex) == D(expected)


@pytest.mark.parametrize(("age", "weight", "scr", "sex", "expected"), [
    (60, 70, "1.0", Sex.MALE, "77.8"),    # (80 × 70) / 72
    (60, 70, "1.0", Sex.FEMALE, "66.1"),  # × 0.85
    (80, 50, "2.0", Sex.MALE, "20.8"),    # (60 × 50) / 144
])
def test_cockcroft_gault_reference_values(age: int, weight: int, scr: str, sex: Sex, expected: str) -> None:
    assert cockcroft_gault(D(age), D(weight), D(scr), sex) == D(expected)


@pytest.mark.parametrize("sex", [Sex.OTHER, Sex.UNKNOWN])
def test_formulas_need_binary_sex(sex: Sex) -> None:
    with pytest.raises(RenalInputError):
        ckd_epi_2021(D(1), D(50), sex)
    with pytest.raises(RenalInputError):
        cockcroft_gault(D(50), D(70), D(1), sex)


@pytest.mark.parametrize(("age", "weight", "scr"), [(50, 70, 0), (50, 0, 1), (140, 70, 1)])
def test_cockcroft_gault_domain(age: int, weight: int, scr: int) -> None:
    with pytest.raises(RenalInputError):
        cockcroft_gault(D(age), D(weight), D(scr), Sex.MALE)


def test_ckd_epi_rejects_non_positive_creatinine() -> None:
    with pytest.raises(RenalInputError):
        ckd_epi_2021(D(0), D(50), Sex.MALE)


def test_results_rounded_to_tenth() -> None:
    v = ckd_epi_2021(D("1.234"), D("57"), Sex.MALE)
    assert v == v.quantize(D("0.1"))


def _float_ckd_epi(scr: float, age: float, female: bool) -> float:
    """Independent float implementation of the published equation (test oracle)."""
    k, a = (0.7, -0.241) if female else (0.9, -0.302)
    r = scr / k
    return float(142 * min(r, 1) ** a * max(r, 1) ** -1.2 * 0.9938 ** age * (1.012 if female else 1))


@pytest.mark.parametrize("sex", [Sex.MALE, Sex.FEMALE])
def test_matches_independent_float_oracle(sex: Sex) -> None:
    for scr in ("0.4", "0.7", "0.9", "1.3", "2.2", "4.8", "9.5"):
        for age in (18, 33, 65, 90):
            ours = ckd_epi_2021(D(scr), D(age), sex)
            oracle = _float_ckd_epi(float(scr), age, sex is Sex.FEMALE)
            assert abs(float(ours) - oracle) <= 0.05 + 1e-9, (scr, age, sex)
