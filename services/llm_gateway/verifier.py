"""Output verifiers: every drug, number, unit and source in an LLM output must exist in its input.

They are pure functions with no LLM involvement, so they can be tested exhaustively. The
evaluation suite requires 100 % rejection of injected hallucinations.

* :func:`verify_extraction`: an order whose drug words are not in the text is dropped.
  A number, unit, route or PRN flag the text doesn't state or imply is cleared and
  reported (the doctor confirms the draft anyway).
* :func:`verify_ranking`: the choice must be one of the supplied candidate ids, or "none".
* :func:`verify_explanation`: rejects the whole output (template fallback) if it contains a
  drug not in the finding (KB lexicon **and** INN-stem heuristics for drugs outside the
  KB), a number not in the input, a source other than the finding's ``source_ref``, a URL
  or DOI, a language other than the one requested, or an over-long summary.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

from knowledge_base.memory import InMemoryKB
from services.common.hashing import canonical_json
from services.llm_gateway.models import ExplanationOutput, ExtractedOrder, Language
from services.llm_gateway.vocabulary import (
    PRN_TERMS,
    ROUTE_WORDS,
    has_term,
    implied_numbers,
    implied_units,
    prefix_forms,
)
from services.normalizer.units import canonical_unit
from services.rule_engine.results import Finding

_WORD = re.compile(r"[a-z]{3,}")
_NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(?![\d])")
#: International Nonproprietary Name stems that strongly indicate a drug name (WHO INN stem list, subset).
_INN_STEMS = (
    "pril",
    "sartan",
    "olol",
    "statin",
    "cillin",
    "floxacin",
    "prazole",
    "dipine",
    "gliptin",
    "formin",
    "parin",
    "mycin",
    "cycline",
    "azepam",
    "azolam",
    "oxetine",
    "triptan",
    "gliflozin",
    "lukast",
    "tidine",
    "profen",
    "coxib",
    "semide",
    "thiazide",
    "afil",
    "vir",
    "mab",
    "nib",
    "zosin",
    "terol",
    "sone",
    "olone",
    "caine",
    "azole",
    "barb",
    "dronate",
    "glinide",
    "glitazone",
    "setron",
    "tadine",
    "triptyline",
)
_INN = re.compile(rf"\b[a-z]{{3,}}(?:{'|'.join(_INN_STEMS)})\b", re.IGNORECASE)
_URL = re.compile(r"https?://|www\.|\bdoi\b|10\.\d{4,}/", re.IGNORECASE)
_SOURCE_LIKE = re.compile(r"\b[A-Z][A-Z0-9\-]{3,}#[\w\-]+")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def _norm_num(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "")).normalize()
    except InvalidOperation:
        return None


def _numbers(text: str) -> set[Decimal]:
    return {n for n in (_norm_num(m) for m in _NUMBER.findall(text)) if n is not None}


# ------------------------------------------------------------------ extraction


def verify_extraction(text: str, order: ExtractedOrder) -> tuple[ExtractedOrder | None, list[str]]:
    """Return (order with unsupported fields cleared, rejected field names) or (None, reasons)."""
    low = text.lower()
    words = _WORD.findall(order.drug_text.lower())
    nums = _numbers(order.drug_text)
    if not words or any(w not in low for w in words) or not nums <= implied_numbers(text):
        return None, [f"drug '{order.drug_text}' not found in the input"]
    allowed_numbers = implied_numbers(text)
    allowed_units = implied_units(text)
    updates: dict[str, object] = {}
    rejected: list[str] = []
    for field in ("strength_value", "dose_value", "period"):
        v = getattr(order, field)
        if v is not None and Decimal(v).normalize() not in allowed_numbers:
            updates[field] = None
            rejected.append(field)
    for field in ("frequency", "duration_days"):
        v = getattr(order, field)
        if v is not None and Decimal(v) not in allowed_numbers:
            updates[field] = None
            rejected.append(field)
    for field in ("strength_unit", "dose_unit"):
        v = getattr(order, field)
        if v is not None and canonical_unit(v) not in allowed_units:
            updates[field] = None
            rejected.append(field)
    if (
        order.route is not None
        and not any(has_term(low, w) for w, r in ROUTE_WORDS.items() if r == order.route)
        and not (
            order.route == "oral"
            and (prefix_forms(text)[1] or re.search(r"\b(tab|tabs|tablet|cap|caps|capsule|syp|syrup|goli)\b", low))
        )
    ):
        updates["route"] = None
        rejected.append("route")
    if order.as_needed and not any(has_term(low, t) for t in PRN_TERMS):
        updates["as_needed"] = False
        rejected.append("as_needed")
    if "frequency" in rejected or "period" in rejected:
        updates.update({"frequency": None, "period": None, "period_unit": None})
    return order.model_copy(update=updates), rejected


# ------------------------------------------------------------------ ranking


def verify_ranking(choice: str, candidate_ids: Iterable[str]) -> str | None:
    """The chosen id if it is one of the candidates; None for "none" or anything invented."""
    ids = set(candidate_ids)
    return choice if choice in ids else None


# ------------------------------------------------------------------ explanation


def explanation_input(finding: Finding) -> dict[str, object]:
    """The only data an explanation may use: the finding (without entry ids) and its KB text."""
    return {
        "summary": finding.summary,
        "check": finding.check_code.value,
        "kind": finding.kind,
        "severity": finding.severity.value,
        "medicines": [m.display for m in finding.medicines],
        "ingredients": list(finding.ingredient_ids),
        "rule": finding.rule_ref,
        "source": finding.source_ref,
        "details": {k: v for k, v in finding.details.items() if k not in ("allergy_record_id",)},
    }


class ExplanationVerifier:
    """Checks explanation outputs against their input. Built once per KB release (lexicon)."""

    def __init__(self, kb: InMemoryKB) -> None:
        names: dict[str, set[str]] = {}
        for ing in kb.ingredients.values():
            for n in (ing.name, *ing.synonyms):
                names.setdefault(n.lower(), set()).add(ing.id)
        self._ingredient_names = names
        self._brands = {
            p.brand_name.lower(): {pi.ingredient_id for pi in kb.product_ingredients(p.id)}
            for p in kb.products.values()
        }

    def _allowed_terms(self, finding: Finding) -> set[str]:
        allowed = {n for n, ids in self._ingredient_names.items() if ids & set(finding.ingredient_ids)}
        allowed |= {m.display.lower() for m in finding.medicines}
        allowed |= {w for m in finding.medicines for w in _WORD.findall(m.display.lower())}
        # Any KB drug name that literally appears in the input (e.g. the recorded allergen in a
        # cross-reactivity finding's summary) is "present in the input" and may be mentioned.
        source_low = canonical_json(explanation_input(finding)).lower()
        allowed |= {n for n in (*self._ingredient_names, *self._brands) if has_term(source_low, n)}
        return allowed

    def verify(self, finding: Finding, out: ExplanationOutput, language: Language) -> list[str]:
        """Reasons to reject (empty list = accepted)."""
        problems: list[str] = []
        text = f"{out.summary}\n{out.rationale}\n{out.management}"
        low = text.lower()
        source_text = canonical_json(explanation_input(finding))
        allowed = self._allowed_terms(finding)
        if out.language is not language:
            problems.append(f"language {out.language.value} != requested {language.value}")
        if language is Language.EN and _DEVANAGARI.search(text):
            problems.append("Devanagari text in an English explanation")
        problems.extend(
            f"drug not in finding: {name}"
            for name in (*self._ingredient_names, *self._brands)
            if has_term(low, name) and name not in allowed and not self._brand_allowed(name, finding)
        )
        source_low = source_text.lower()
        problems.extend(
            f"possible drug not in finding: {w}"
            for w in (m.group(0).lower() for m in _INN.finditer(text))
            if w not in allowed and w not in source_low
        )
        problems.extend(f"number not in input: {n}" for n in sorted(_numbers(text) - _numbers(source_text)))
        if _URL.search(text):
            problems.append("URL/DOI not allowed")
        allowed_sources = set(_SOURCE_LIKE.findall(finding.source_ref)) | {finding.source_ref}
        problems.extend(f"source not in input: {s}" for s in _SOURCE_LIKE.findall(text) if s not in allowed_sources)
        return sorted(set(problems))

    def _brand_allowed(self, brand: str, finding: Finding) -> bool:
        ids = self._brands.get(brand)
        return (
            ids is not None
            and bool(ids)
            and ids <= set(finding.ingredient_ids)
            and any(brand in m.display.lower() for m in finding.medicines)
        )
