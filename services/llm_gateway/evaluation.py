"""LLM / extractor evaluation: dataset generation, field-level precision/recall, report.

* :func:`generate_cases`: a deterministic synthetic set (English + Hinglish shorthand over
  the synthetic KB's brands and generics) with gold extractions. SYNTHETIC — NOT FOR
  CLINICAL USE. The generator and the rule-based parser share the shorthand vocabulary,
  so the baseline's score on generated cases measures vocabulary coverage, not real-world
  accuracy. Real doctor-written orders are needed for that (TODO: data collection under ethics approval).
* Handwritten cases (``tests/llm_eval/handwritten.yaml``) use freer phrasing.
* :func:`score`: field-level precision/recall over ordered order lists.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict

from services.llm_gateway.models import ExtractedOrder

FIELDS = ("drug_text", "strength_value", "strength_unit", "dose_value", "dose_unit", "frequency", "period",
          "period_unit", "as_needed", "duration_days", "route")


class EvalCase(BaseModel):
    """One free-text input with its gold orders."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    language: str
    text: str
    gold: list[ExtractedOrder]


_TABLETS = ["Synthamol 500", "Synbrufen 400", "Synfarin 5", "Synformin 500", "Synprazole 20", "Synpril 10",
            "Synlactone 25", "Synaspirin 75", "Synvastin 20", "Synaprox 250", "Synclar 500"]
_CAPSULES = ["Synamox 500", "Syncefalex 500"]
_GENERICS = [("Paracetamol", "650", "mg"), ("Metformin", "500", "mg"), ("Amoxicillin", "250", "mg"),
             ("Warfarin", "2", "mg"), ("Ibuprofen", "400", "mg"), ("Omeprazole", "20", "mg")]
#: (text, frequency, period, unit, is_grid, language)
_FREQ = [("OD", 1, 1, "d", False, "en"), ("BD", 2, 1, "d", False, "en"), ("TDS", 3, 1, "d", False, "en"),
         ("QID", 4, 1, "d", False, "en"), ("HS", 1, 1, "d", False, "en"), ("twice daily", 2, 1, "d", False, "en"),
         ("once a day", 1, 1, "d", False, "en"), ("q8h", 1, 8, "h", False, "en"),
         ("every 6 hours", 1, 6, "h", False, "en"), ("1-0-1", 2, 1, "d", True, "en"), ("1-1-1", 3, 1, "d", True, "en"),
         ("0-0-1", 1, 1, "d", True, "en"), ("din me do baar", 2, 1, "d", False, "hinglish"),
         ("din me teen baar", 3, 1, "d", False, "hinglish"), ("subah sham", 2, 1, "d", False, "hinglish"),
         ("raat ko", 1, 1, "d", False, "hinglish"), ("har 8 ghante", 1, 8, "h", False, "hinglish"),
         ("rozana", 1, 1, "d", False, "hinglish")]
_DUR = [("", None), ("x 5 days", 5), ("for 7 days", 7), ("5 din", 5), ("3 din tak", 3), ("for 2 weeks", 14),
        ("x 10 days", 10)]
_PRN = [("", False), ("SOS", True), ("zarurat par", True), ("PRN", True)]


def _order(**kw: Any) -> ExtractedOrder:  # noqa: ANN401
    return ExtractedOrder(**kw)


def generate_cases(n: int = 240, seed: int = 20261130) -> list[EvalCase]:
    """Deterministic synthetic cases with gold extractions."""
    rnd = random.Random(seed)  # noqa: S311  # nosec B311 - deterministic eval data, not security
    cases: list[EvalCase] = []
    for i in range(n):
        kind = rnd.choice(["tab", "tab", "cap", "generic", "syrup", "bare"])
        freq_text, freq, period, punit, is_grid, lang = rnd.choice(_FREQ)
        dur_text, dur = rnd.choice(_DUR)
        prn_text, prn = rnd.choice(_PRN) if rnd.random() < 0.3 else ("", False)
        strength_value = strength_unit = None
        dose_value: Decimal | None = None
        dose_unit: str | None = None
        route: str | None = None
        dose_text = ""
        if kind == "syrup":
            drug, prefix, route = "Synthamol Suspension", "Syp", "oral"
            dose_text, dose_value, dose_unit = rnd.choice(
                [("5 ml", Decimal(5), "mL"), ("10 ml", Decimal(10), "mL"), ("1 tsp", Decimal(5), "mL"),
                 ("ek chammach", Decimal(5), "mL")])
        elif kind == "generic":
            name, sv, su = rnd.choice(_GENERICS)
            drug, prefix, route = name, "Tab", "oral"
            strength_value, strength_unit = Decimal(sv), su
            name_text = f"{name} {sv} {su}"
        else:
            drug = rnd.choice(_CAPSULES if kind == "cap" else _TABLETS)
            prefix = {"tab": rnd.choice(["Tab", "Tab.", "T."]), "cap": "Cap", "bare": ""}[kind]
            route = "oral" if prefix else None
        unit_word = "{capsule}" if kind == "cap" else ("{tablet}" if prefix and kind != "syrup" else None)
        if kind != "syrup":
            if is_grid:
                dose_value, dose_unit = Decimal(1), unit_word
            elif rnd.random() < 0.4 and unit_word:
                dose_text, dose_value = rnd.choice([("1 tab", Decimal(1)), ("2 tabs", Decimal(2)),
                                                    ("ek goli", Decimal(1)), ("do goli", Decimal(2))]) \
                    if unit_word == "{tablet}" else rnd.choice([("1 cap", Decimal(1)), ("2 caps", Decimal(2))])
                dose_unit = unit_word
            elif unit_word:
                dose_value, dose_unit = Decimal(1), unit_word  # "Tab X OD" implies one tablet
        drug_text_out = drug
        text_drug = name_text if kind == "generic" else drug
        parts = [prefix, text_drug, dose_text, freq_text, prn_text, dur_text]
        text = " ".join(p for p in parts if p)
        if kind == "generic":
            dose_value = dose_value if dose_text else (Decimal(1) if is_grid or unit_word else None)
            dose_unit = dose_unit if dose_value is not None else None
        cases.append(EvalCase(id=f"gen-{i:03d}", language=lang if lang != "en" or rnd.random() > 0.1 else "en",
                              text=text, gold=[_order(
                                  drug_text=drug_text_out, strength_value=strength_value, strength_unit=strength_unit,
                                  dose_value=dose_value, dose_unit=dose_unit, frequency=freq, period=Decimal(period),
                                  period_unit=punit, as_needed=prn, duration_days=dur, route=route)]))
    return cases


# ------------------------------------------------------------------ scoring

@dataclass
class FieldScore:
    """Counts for one field."""

    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float:
        """TP / (TP + FP)."""
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 1.0

    @property
    def recall(self) -> float:
        """TP / (TP + FN)."""
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 1.0


@dataclass
class EvalReport:
    """Field-level precision/recall plus order-level counts."""

    fields: dict[str, FieldScore] = field(default_factory=lambda: {f: FieldScore() for f in FIELDS})
    cases: int = 0
    exact_cases: int = 0
    missing_orders: int = 0
    extra_orders: int = 0
    failures: list[str] = field(default_factory=list)


def _norm(name: str, value: object) -> object:
    if value is None:
        return None
    if name == "drug_text":
        return " ".join(str(value).casefold().split())
    if isinstance(value, Decimal):
        return value.normalize()
    return value


def score(cases: Iterable[EvalCase], extract: Callable[[str], list[ExtractedOrder]]) -> EvalReport:
    """Run ``extract`` over every case and score field by field (orders aligned by position)."""
    rep = EvalReport()
    for case in cases:
        rep.cases += 1
        pred = extract(case.text)
        exact = len(pred) == len(case.gold)
        rep.missing_orders += max(0, len(case.gold) - len(pred))
        rep.extra_orders += max(0, len(pred) - len(case.gold))
        for idx in range(max(len(pred), len(case.gold))):
            g = case.gold[idx] if idx < len(case.gold) else None
            p = pred[idx] if idx < len(pred) else None
            for f in FIELDS:
                gv = _norm(f, getattr(g, f)) if g else None
                pv = _norm(f, getattr(p, f)) if p else None
                if f == "as_needed":  # boolean: score the positive class
                    gv = gv or None
                    pv = pv or None
                s = rep.fields[f]
                if gv is not None and pv == gv:
                    s.tp += 1
                else:
                    if pv is not None:
                        s.fp += 1
                    if gv is not None:
                        s.fn += 1
                    if gv != pv:
                        exact = False
        if exact:
            rep.exact_cases += 1
        elif len(rep.failures) < 25:
            rep.failures.append(case.id)
    return rep


def render(rep: EvalReport, title: str) -> str:
    """Markdown report."""
    lines = [f"# {title}", "", f"Cases: {rep.cases} · exact: {rep.exact_cases} "
             f"({100 * rep.exact_cases / max(rep.cases, 1):.1f} %) · missing orders: {rep.missing_orders} · "
             f"extra orders: {rep.extra_orders}", "", "| field | precision | recall | TP | FP | FN |",
             "|---|---|---|---|---|---|"]
    lines += [f"| {f} | {s.precision:.3f} | {s.recall:.3f} | {s.tp} | {s.fp} | {s.fn} |" for f, s in rep.fields.items()]
    if rep.failures:
        lines += ["", "Non-exact cases (first 25): " + ", ".join(rep.failures)]
    return "\n".join(lines) + "\n"
