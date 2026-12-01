"""Trained model artefact and scoring (pure Python: the service needs no ML library).

The artefact is JSON with numbers only (standardisation, coefficients, intercept, band cut-offs),
never pickled code, so loading a model file can't execute anything. It is sealed with a SHA-256
checksum over its canonical form and records what it was trained on, how well it did on held-out
data, and whether the data were synthetic.

Logistic regression is deliberate: every score decomposes exactly into per-feature contributions,
so a reviewer can see *why* a patient scored high.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.risk_model.features import FEATURE_NAMES, FEATURE_SET_VERSION, vector

MODEL_FORMAT: Final = "som-risk-logreg/1"

Band = Literal["low", "medium", "high"]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TrainingInfo(_M):
    """Provenance of the training data (no patient data, only counts and a fingerprint)."""

    rows: int = Field(ge=1)
    positives: int = Field(ge=0)
    data_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    synthetic: bool
    trained_at: str
    trained_by: str
    seed: int
    library: str


class Metrics(_M):
    """Held-out performance (test split never used for fitting)."""

    test_rows: int
    auroc: float
    brier: float
    #: Observed outcome rate in each predicted band on the test split.
    observed_rate_by_band: dict[str, float | None]
    #: Calibration: (mean predicted, observed) per probability decile.
    calibration: list[tuple[float, float]]


class RiskModel(_M):
    """A sealed, versioned risk model."""

    format: Literal["som-risk-logreg/1"] = MODEL_FORMAT
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    version: str = Field(min_length=1, max_length=32)
    #: What the model predicts, in words. TODO(clinical-review): the hospital's outcome definition.
    outcome: str = Field(min_length=1, max_length=500)
    feature_set_version: str
    feature_names: tuple[str, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]
    coefficients: tuple[float, ...]
    intercept: float
    #: Probability cut-offs: < medium → low, < high → medium, else high.
    band_medium: float = Field(gt=0, lt=1)
    band_high: float = Field(gt=0, lt=1)
    training: TrainingInfo
    metrics: Metrics
    checksum: str = ""

    @model_validator(mode="after")
    def _shape(self) -> RiskModel:
        n = len(self.feature_names)
        if not (len(self.means) == len(self.scales) == len(self.coefficients) == n):
            raise ValueError("means, scales and coefficients must match feature_names")
        if any(s <= 0 or not math.isfinite(s) for s in self.scales):
            raise ValueError("scales must be positive and finite")
        if not all(math.isfinite(v) for v in (*self.means, *self.coefficients, self.intercept)):
            raise ValueError("model parameters must be finite")
        if self.band_medium >= self.band_high:
            raise ValueError("band_medium must be below band_high")
        return self

    @property
    def model_id(self) -> str:
        """Short, stable identity stored with every shadow score."""
        return f"{self.name}@{self.version}#{self.checksum[:12]}"

    def canonical(self) -> bytes:
        """Canonical JSON (sorted keys, no checksum) that the checksum covers."""
        body = self.model_dump(mode="json", exclude={"checksum"})
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()

    def sealed(self) -> RiskModel:
        """A copy with the checksum set."""
        return self.model_copy(update={"checksum": hashlib.sha256(self.canonical()).hexdigest()})

    def score(self, features: Mapping[str, float]) -> RiskScore:
        """Probability, band and the features that pushed the score up the most."""
        x = vector(features, self.feature_names)
        contrib = [c * (v - m) / s for c, v, m, s in zip(self.coefficients, x, self.means, self.scales, strict=True)]
        z = self.intercept + sum(contrib)
        p = 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))
        band: Band = "low" if p < self.band_medium else "medium" if p < self.band_high else "high"
        top = sorted(
            ((n, round(c, 4)) for n, c in zip(self.feature_names, contrib, strict=True) if c > 0),
            key=lambda t: (-t[1], t[0]),
        )[:5]
        return RiskScore(model_id=self.model_id, probability=round(p, 5), band=band, top_factors=tuple(top))


class RiskScore(_M):
    """One shadow prediction (never shown to clinicians)."""

    model_id: str
    probability: float = Field(ge=0, le=1)
    band: Band
    #: (feature name, contribution to the log-odds), largest first; only factors raising the risk.
    top_factors: tuple[tuple[str, float], ...]


class ModelRejectedError(ValueError):
    """The model file is malformed, tampered with, or doesn't fit this service."""


def load(path: Path, *, allow_synthetic: bool) -> RiskModel:
    """Load and verify a model file. Raises :class:`ModelRejectedError`."""
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
        model = RiskModel.model_validate(raw)
    except (OSError, ValueError) as exc:
        raise ModelRejectedError(f"risk model file unreadable or invalid: {type(exc).__name__}") from exc
    if hashlib.sha256(model.canonical()).hexdigest() != model.checksum:
        raise ModelRejectedError("risk model checksum mismatch (file altered after training)")
    if model.feature_set_version != FEATURE_SET_VERSION or model.feature_names != FEATURE_NAMES:
        raise ModelRejectedError(
            f"risk model uses feature set {model.feature_set_version}; this service computes {FEATURE_SET_VERSION}"
        )
    if model.training.synthetic and not allow_synthetic:
        raise ModelRejectedError("risk model was trained on synthetic data")
    return model
