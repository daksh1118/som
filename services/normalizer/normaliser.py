"""Brand/product text → KB product → ingredients + base-unit strengths (workflow step S4).

Resolution order (specification §S4):

1. exact code match: SNOMED CT product/substance id, or KB id (also how a clinician's
   selection is fed back);
2. exact brand-name dictionary match (case/space-insensitive, dose-form prefix removed);
   2b. exact ingredient name/synonym match (generic prescribing, e.g. "Paracetamol 650 mg");
3. trigram fuzzy match (pg_trgm-compatible) → top-k candidates;
4. (Phase 5) LLM chooses ONE candidate id from that list or "none";
5. confidence < threshold → ``NEEDS_CLINICIAN_SELECTION``.

Safety rules beyond the specification (ADR-0005, hazard H-NORM-01 "wrong brand mapping"):

* a fuzzy match is never auto-accepted if a number in the text (e.g. "650") does not
  appear in the candidate's name or strengths;
* a fuzzy match is never auto-accepted if the runner-up scores within the ambiguity margin;
* a brand name shared by several products always needs clinician selection.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from knowledge_base.memory import InMemoryKB
from services.common.config import ClinicalThresholds
from services.normalizer.models import (
    Candidate,
    Component,
    NormalisationResult,
    ResolutionMethod,
    ResolutionStatus,
)
from services.normalizer.text import DEFAULT_FORM_PREFIXES, clean, numbers, parse_generic
from services.normalizer.trigram import ScoredKey, TrigramIndex
from services.normalizer.units import Quantity, UnsupportedUnitError, canonical_unit, to_base

_ONE = Decimal(1)
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class NormaliserConfig:
    """Tunable normaliser behaviour (values come from ``ClinicalThresholds``)."""

    min_confidence: Decimal = Decimal("0.85")
    ambiguity_margin: Decimal = Decimal("0.05")
    candidate_limit: int = 5
    candidate_min_score: Decimal = Decimal("0.3")
    form_prefixes: tuple[str, ...] = DEFAULT_FORM_PREFIXES

    @classmethod
    def from_thresholds(cls, thresholds: ClinicalThresholds) -> NormaliserConfig:
        """Take the confidence threshold and ambiguity margin from service configuration."""
        return cls(min_confidence=thresholds.normaliser_min_confidence.value,
                   ambiguity_margin=thresholds.normaliser_ambiguity_margin.value)


def _base(q: Quantity) -> Quantity | None:
    try:
        return to_base(q)
    except UnsupportedUnitError:
        return None


class Normaliser:
    """Resolves medicine descriptions against one immutable KB release."""

    def __init__(self, kb: InMemoryKB, config: NormaliserConfig | None = None) -> None:
        self._kb = kb
        self._cfg = config or NormaliserConfig()
        names: dict[str, set[str]] = {}
        for ing in kb.ingredients.values():
            for n in (ing.name, *ing.synonyms):
                names.setdefault(n.casefold(), set()).add(ing.id)
        # Names claimed by more than one ingredient are ambiguous and excluded from exact match.
        self._ingredient_by_name = {n: next(iter(ids)) for n, ids in names.items() if len(ids) == 1}
        entries = [(f"p:{p.id}", p.brand_name) for p in kb.products.values()]
        entries += [(f"i:{iid}#{n}", n) for n, iid in self._ingredient_by_name.items()]
        self._index = TrigramIndex(entries)

    @property
    def kb(self) -> InMemoryKB:
        """The KB release this normaliser resolves against."""
        return self._kb

    # ------------------------------------------------------------------ builders

    def _product_result(self, product_id: str, method: ResolutionMethod, confidence: Decimal,
                        notes: tuple[str, ...] = (), candidates: tuple[Candidate, ...] = ()) -> NormalisationResult:
        comps = tuple(
            Component(
                ingredient_id=pi.ingredient_id,
                strength=_base(Quantity(value=pi.strength_value, unit=pi.strength_unit_ucum)),
                strength_original=Quantity(value=pi.strength_value, unit=pi.strength_unit_ucum),
            )
            for pi in sorted(self._kb.product_ingredients(product_id), key=lambda x: x.ingredient_id)
        )
        return NormalisationResult(status=ResolutionStatus.RESOLVED, method=method, confidence=confidence,
                                   product_id=product_id, components=comps, candidates=candidates, notes=notes)

    def _ingredient_result(self, ingredient_id: str, method: ResolutionMethod, confidence: Decimal,
                           strength: Quantity | None, notes: list[str]) -> NormalisationResult:
        base = None
        if strength is not None:
            base = _base(strength)
            if base is None:
                notes.append("strength unit not supported; strength ignored")
        comp = Component(ingredient_id=ingredient_id, strength=base, strength_original=strength if base else None)
        return NormalisationResult(status=ResolutionStatus.RESOLVED, method=method, confidence=confidence,
                                   components=(comp,), notes=tuple(notes))

    def _candidate(self, hit: ScoredKey) -> Candidate:
        kind, _, rest = hit.key.partition(":")
        if kind == "p":
            return Candidate(product_id=rest, label=self._kb.products[rest].brand_name, score=hit.score)
        iid, _, name = rest.partition("#")
        return Candidate(ingredient_id=iid, label=name, score=hit.score)

    def _numbers_agree(self, query_numbers: frozenset[Decimal], cand: Candidate) -> bool:
        if not query_numbers or cand.product_id is None:
            return True
        product = self._kb.products[cand.product_id]
        known = numbers(product.brand_name) | {
            pi.strength_value.normalize() for pi in self._kb.product_ingredients(product.id)
        }
        return query_numbers <= known

    # ------------------------------------------------------------------ public

    def resolve(self, text: str | None = None, code: str | None = None,
                strength: Quantity | None = None) -> NormalisationResult:
        """Resolve one medicine. ``strength`` is the structured order strength, if any."""
        notes: list[str] = []
        if code:
            kb = self._kb
            if code in kb.products_by_snomed:
                return self._product_result(kb.products_by_snomed[code].id, ResolutionMethod.SNOMED_CODE, _ONE)
            if code in kb.products:
                return self._product_result(code, ResolutionMethod.KB_PRODUCT_ID, _ONE)
            if code in kb.ingredients_by_snomed:
                return self._ingredient_result(kb.ingredients_by_snomed[code].id, ResolutionMethod.SNOMED_CODE,
                                               _ONE, strength, notes)
            if code in kb.ingredients:
                return self._ingredient_result(code, ResolutionMethod.KB_PRODUCT_ID, _ONE, strength, notes)
            notes.append("code not found in KB release")
        if not text or not text.strip():
            return NormalisationResult(status=ResolutionStatus.UNRESOLVED, method=ResolutionMethod.NONE,
                                       confidence=_ZERO, notes=(*notes, "no text to resolve"))

        cleaned = clean(text, self._cfg.form_prefixes)
        exact = self._kb.products_for_brand(text) or self._kb.products_for_brand(cleaned)
        if len(exact) == 1:
            return self._product_result(exact[0].id, ResolutionMethod.BRAND_EXACT, _ONE, tuple(notes))
        if len(exact) > 1:
            cands = tuple(Candidate(product_id=p.id, label=p.brand_name, score=_ONE)
                          for p in sorted(exact, key=lambda p: p.id))
            return NormalisationResult(status=ResolutionStatus.NEEDS_CLINICIAN_SELECTION,
                                       method=ResolutionMethod.BRAND_EXACT, confidence=_ZERO, candidates=cands,
                                       notes=(*notes, "brand name matches several products"))

        generic = parse_generic(cleaned)
        ingredient_id = self._ingredient_by_name.get(generic.name.casefold())
        if ingredient_id is not None:
            text_strength = (Quantity(value=generic.strength_value, unit=canonical_unit(generic.strength_unit))
                             if generic.strength_value is not None and generic.strength_unit else None)
            if strength is not None and text_strength is not None and _base(strength) != _base(text_strength):
                return NormalisationResult(
                    status=ResolutionStatus.NEEDS_CLINICIAN_SELECTION, method=ResolutionMethod.INGREDIENT_EXACT,
                    confidence=_ZERO,
                    candidates=(Candidate(ingredient_id=ingredient_id, label=generic.name, score=_ONE),),
                    notes=(*notes, "strength in text differs from structured strength"))
            return self._ingredient_result(ingredient_id, ResolutionMethod.INGREDIENT_EXACT, _ONE,
                                           strength or text_strength, notes)

        return self._fuzzy(cleaned, strength, notes)

    def _fuzzy(self, cleaned: str, strength: Quantity | None, notes: list[str]) -> NormalisationResult:
        hits = self._index.search(cleaned, limit=self._cfg.candidate_limit * 3,
                                  min_score=self._cfg.candidate_min_score)
        # Several synonyms of one ingredient may hit; keep the best per product/ingredient.
        seen: set[str] = set()
        cands: list[Candidate] = []
        for h in hits:
            c = self._candidate(h)
            key = c.product_id or f"ing:{c.ingredient_id}"
            if key not in seen:
                seen.add(key)
                cands.append(c)
        cands = cands[: self._cfg.candidate_limit]
        if not cands:
            return NormalisationResult(status=ResolutionStatus.UNRESOLVED, method=ResolutionMethod.FUZZY,
                                       confidence=_ZERO, notes=(*notes, "no KB candidate above minimum similarity"))
        top = cands[0]
        problems: list[str] = []
        if top.score < self._cfg.min_confidence:
            problems.append("best match below confidence threshold")
        if len(cands) > 1 and top.score - cands[1].score < self._cfg.ambiguity_margin:
            problems.append("runner-up candidate within ambiguity margin")
        if not self._numbers_agree(numbers(cleaned), top):
            problems.append("numbers in text do not match the candidate's strength")
        if problems:
            return NormalisationResult(status=ResolutionStatus.NEEDS_CLINICIAN_SELECTION,
                                       method=ResolutionMethod.FUZZY, confidence=top.score,
                                       candidates=tuple(cands), notes=(*notes, *problems))
        if top.product_id is not None:
            return self._product_result(top.product_id, ResolutionMethod.FUZZY, top.score,
                                        tuple(notes), tuple(cands))
        if top.ingredient_id is None:  # pragma: no cover - a candidate is a product xor an ingredient
            raise ValueError("candidate without product or ingredient")
        return self._ingredient_result(top.ingredient_id, ResolutionMethod.FUZZY, top.score, strength, notes)
