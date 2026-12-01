"""Train, evaluate and seal a risk model from labelled cases (the hospital's own team runs this).

Input: JSON Lines, one case per line ``{"input": <EngineInput JSON>, "outcome": 0|1}`` (optionally
``"synthetic": true``). The rule engine runs over each case with the given KB, the features are
extracted exactly as the service will extract them, and a logistic regression is fitted on a
stratified 75 % split. Performance is measured on the held-out 25 %, and the sealed artefact
records it. Training needs the ``ml`` dependency group (``uv sync --group ml``); the service doesn't.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from knowledge_base.memory import InMemoryKB
from services.risk_model.features import FEATURE_NAMES, FEATURE_SET_VERSION, extract, vector
from services.risk_model.model import Metrics, RiskModel, TrainingInfo
from services.rule_engine.engine import evaluate
from services.rule_engine.inputs import EngineInput
from services.rule_engine.policy import LoadedPolicy

MIN_ROWS = 200
MIN_PER_CLASS = 20


class TrainingDataError(ValueError):
    """The training file can't produce a trustworthy model."""


@dataclass(frozen=True)
class Dataset:
    """Feature matrix, labels and provenance."""

    x: list[list[float]]
    y: list[int]
    synthetic: bool
    sha256: str


def read_cases(raw: bytes) -> Iterator[tuple[EngineInput, int, bool]]:
    """Parse labelled cases: (engine input, outcome, synthetic flag) per non-blank line."""
    for n, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row: dict[str, Any] = json.loads(line)
            inp = EngineInput.model_validate(row["input"])
            outcome = row["outcome"]
        except (ValueError, KeyError, TypeError) as exc:
            raise TrainingDataError(f"line {n}: not a valid case ({type(exc).__name__})") from exc
        if outcome not in (0, 1) or isinstance(outcome, bool):
            raise TrainingDataError(f"line {n}: outcome must be 0 or 1")
        yield inp, outcome, bool(row.get("synthetic", False))


def featurise(path: Path, kb: InMemoryKB, policy: LoadedPolicy) -> Dataset:
    """Read cases, run the rule engine on each, and extract features."""
    raw = path.read_bytes()
    x: list[list[float]] = []
    y: list[int] = []
    synthetic = False
    for inp, outcome, synth in read_cases(raw):
        synthetic = synthetic or synth
        x.append(vector(extract(inp, kb, policy.policy, evaluate(inp, kb, policy))))
        y.append(outcome)
    positives = sum(y)
    if len(y) < MIN_ROWS or positives < MIN_PER_CLASS or len(y) - positives < MIN_PER_CLASS:
        raise TrainingDataError(
            f"need at least {MIN_ROWS} cases with {MIN_PER_CLASS}+ of each outcome; "
            f"got {len(y)} cases, {positives} with the outcome"
        )
    return Dataset(x=x, y=y, synthetic=synthetic, sha256=hashlib.sha256(raw).hexdigest())


def fit(
    data: Dataset,
    *,
    name: str,
    version: str,
    outcome: str,
    band_medium: float,
    band_high: float,
    trained_by: str,
    seed: int = 7,
    regularisation: float = 1.0,
) -> RiskModel:
    """Fit on a stratified split, measure on the held-out part, return the sealed model."""
    try:
        import numpy as np  # noqa: PLC0415 (training-only dependency)
        import sklearn  # noqa: PLC0415
        from sklearn.linear_model import LogisticRegression  # noqa: PLC0415
        from sklearn.metrics import brier_score_loss, roc_auc_score  # noqa: PLC0415
        from sklearn.model_selection import train_test_split  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover (depends on the environment)
        raise RuntimeError("training needs the ml dependency group: uv sync --group ml") from exc

    x = np.asarray(data.x, dtype=float)
    y = np.asarray(data.y, dtype=int)
    x_tr, x_te, y_tr, y_te = train_test_split(x, y, test_size=0.25, random_state=seed, stratify=y)
    means = x_tr.mean(axis=0)
    scales = x_tr.std(axis=0)
    scales[scales == 0] = 1.0
    clf = LogisticRegression(C=regularisation, max_iter=2000, random_state=seed)
    clf.fit((x_tr - means) / scales, y_tr)
    p_te = clf.predict_proba((x_te - means) / scales)[:, 1]

    def rate(lo: float, hi: float) -> float | None:
        mask = (p_te >= lo) & (p_te < hi)
        return round(float(y_te[mask].mean()), 4) if mask.any() else None

    order = np.argsort(p_te, kind="stable")
    calibration = [
        (round(float(p_te[idx].mean()), 4), round(float(y_te[idx].mean()), 4))
        for idx in np.array_split(order, 10)
        if len(idx)
    ]
    metrics = Metrics(
        test_rows=len(y_te),
        auroc=round(float(roc_auc_score(y_te, p_te)), 4),
        brier=round(float(brier_score_loss(y_te, p_te)), 4),
        observed_rate_by_band={
            "low": rate(0.0, band_medium), "medium": rate(band_medium, band_high), "high": rate(band_high, 1.01),
        },
        calibration=calibration,
    )
    return RiskModel(
        name=name,
        version=version,
        outcome=outcome,
        feature_set_version=FEATURE_SET_VERSION,
        feature_names=FEATURE_NAMES,
        means=tuple(round(float(v), 8) for v in means),
        scales=tuple(round(float(v), 8) for v in scales),
        coefficients=tuple(round(float(v), 8) for v in clf.coef_[0]),
        intercept=round(float(clf.intercept_[0]), 8),
        band_medium=band_medium,
        band_high=band_high,
        training=TrainingInfo(
            rows=len(data.y), positives=int(sum(data.y)), data_sha256=data.sha256, synthetic=data.synthetic,
            trained_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), trained_by=trained_by, seed=seed,
            library=f"scikit-learn {sklearn.__version__}",
        ),
        metrics=metrics,
    ).sealed()


def model_card(model: RiskModel) -> str:
    """Plain-text summary for reviewers."""
    t, m = model.training, model.metrics
    lines: Sequence[str] = (
        f"Model:      {model.model_id}",
        f"Predicts:   {model.outcome}",
        f"Trained:    {t.trained_at} by {t.trained_by} on {t.rows} cases ({t.positives} with the outcome)"
        + ("  [SYNTHETIC DATA - NOT FOR CLINICAL USE]" if t.synthetic else ""),
        f"Held out:   {m.test_rows} cases   AUROC {m.auroc}   Brier {m.brier}",
        f"Bands:      low < {model.band_medium} <= medium < {model.band_high} <= high",
        "Observed outcome rate per band (held out): "
        + ", ".join(f"{k} {'n/a' if v is None else v}" for k, v in m.observed_rate_by_band.items()),
        "Strongest factors (standardised coefficient):",
        *(f"  {n:<28} {c:+.3f}" for n, c in sorted(zip(model.feature_names, model.coefficients, strict=True),
                                                    key=lambda t: -abs(t[1]))[:8]),
    )
    return "\n".join(lines)
