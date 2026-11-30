"""LLM gateway: the only component that talks to the language model (principle 2).

Three jobs only:

a) **extract** structured orders from free text / ASR transcripts (S2). Results are
   drafts that the doctor must confirm. When the LLM is down, the rule-based parser is used;
   either way every value goes through :func:`verify_extraction`.
b) **rank** KB-supplied brand candidates (S4 step 4). The LLM may only pick an id from the
   list or "none". Its pick only re-orders the candidates; it never resolves a medicine
   (status stays ``needs_clinician_selection``, ADR-0005).
c) **explain** findings the rule engine already produced (S8). Temperature 0, 3 s
   timeout, verifier. Any failure or rejection → template explanation.

Never on the synchronous check path. No PHI to third parties: the model is self-hosted, and
explanations receive only the finding (drug names, KB text), never patient identifiers.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from knowledge_base.memory import InMemoryKB
from services.common.config import LLMSettings
from services.common.logs import get_logger
from services.llm_gateway import rule_extractor
from services.llm_gateway.client import LLMClient, LLMUnavailableError
from services.llm_gateway.models import (
    DraftCandidate,
    Explanation,
    ExplanationOutput,
    ExplanationSource,
    ExtractedOrder,
    ExtractionOutput,
    ExtractionResult,
    ExtractionSource,
    Language,
    RankingOutput,
)
from services.llm_gateway.prompts import explanation_prompt, extraction_prompt, ranking_prompt
from services.llm_gateway.sanitize import sanitize
from services.llm_gateway.templates import template_explanation
from services.llm_gateway.verifier import ExplanationVerifier, explanation_input, verify_extraction, verify_ranking
from services.normalizer.models import Candidate, NormalisationResult, ResolutionMethod, ResolutionStatus
from services.normalizer.normaliser import Normaliser
from services.normalizer.units import Quantity, canonical_unit
from services.rule_engine.results import Finding

log = get_logger(__name__)

WARN_INJECTION = "The order text contains instruction-like phrases; review the extracted drafts carefully."
WARN_TRUNCATED = "The order text was too long and was truncated."
WARN_FALLBACK = "Language model unavailable; drafts were produced by the rule-based parser."


class LLMGateway:
    """Owns prompts, schemas, timeouts, verification and fallbacks."""

    def __init__(self, settings: LLMSettings, client: LLMClient | None) -> None:
        self._s = settings
        self._llm = client
        self._verifiers: dict[str, ExplanationVerifier] = {}

    # -------------------------------------------------------------- S2 extraction

    async def extract_orders(self, text: str, normaliser: Normaliser) -> ExtractionResult:
        """Free text → verified draft orders (always requiring confirmation)."""
        clean = sanitize(text, self._s.max_input_chars)
        warnings = [
            w for w, on in ((WARN_INJECTION, clean.suspected_injection), (WARN_TRUNCATED, clean.truncated)) if on
        ]
        orders: list[ExtractedOrder]
        source = ExtractionSource.LLM
        try:
            if self._llm is None:
                raise LLMUnavailableError("Language model disabled.")  # noqa: TRY301 (unified fallback path)
            system, user = extraction_prompt(clean.text)
            raw = await self._llm.complete_json(
                system=system,
                user=user,
                schema=ExtractionOutput.model_json_schema(),
                timeout_s=self._s.extraction_timeout_s,
                max_tokens=800,
                task="extract",
            )
            orders = ExtractionOutput.model_validate(raw).orders
        except (LLMUnavailableError, ValidationError) as exc:
            log.warning("llm_gateway.extract_fallback", error_type=type(exc).__name__)
            orders = rule_extractor.extract(clean.text)
            source = ExtractionSource.RULE_BASED
            warnings.append(WARN_FALLBACK)
        drafts: list[DraftCandidate] = []
        rejected: list[str] = []
        for order in orders:
            verified, problems = verify_extraction(clean.text, order)
            if verified is None:
                rejected.extend(problems)
                continue
            drafts.append(
                DraftCandidate(
                    order=verified, normalisation=self._normalise(verified, normaliser), rejected_fields=tuple(problems)
                )
            )
        return ExtractionResult(
            source=source, drafts=tuple(drafts), rejected_orders=tuple(rejected), warnings=tuple(warnings)
        )

    @staticmethod
    def _normalise(order: ExtractedOrder, normaliser: Normaliser) -> NormalisationResult:
        strength = None
        if order.strength_value is not None and order.strength_unit:
            strength = Quantity(value=order.strength_value, unit=canonical_unit(order.strength_unit))
        if order.strength_value is not None:
            combined = normaliser.resolve(text=f"{order.drug_text} {order.strength_value.normalize():f}")
            if combined.resolved:
                return combined
        return normaliser.resolve(text=order.drug_text, strength=strength)

    # -------------------------------------------------------------- S4 step 4 ranking

    async def rank(self, query: str, result: NormalisationResult) -> NormalisationResult:
        """Let the LLM suggest one KB candidate; it is moved first, and the status is unchanged."""
        if (
            self._llm is None
            or result.status is not ResolutionStatus.NEEDS_CLINICIAN_SELECTION
            or not result.candidates
        ):
            return result
        ids = [self._cid(c) for c in result.candidates]
        clean = sanitize(query, 200)
        system, user = ranking_prompt(
            clean.text, [{"id": i, "label": c.label} for i, c in zip(ids, result.candidates, strict=True)]
        )
        try:
            raw = await self._llm.complete_json(
                system=system,
                user=user,
                schema=RankingOutput.model_json_schema(),
                timeout_s=self._s.ranking_timeout_s,
                max_tokens=40,
                task="rank",
            )
            choice = verify_ranking(RankingOutput.model_validate(raw).choice, ids)
        except (LLMUnavailableError, ValidationError) as exc:
            log.warning("llm_gateway.rank_unavailable", error_type=type(exc).__name__)
            return result
        if choice is None:
            return result.model_copy(update={"notes": (*result.notes, "LLM ranking: no candidate suggested")})
        ordered: list[Candidate] = sorted(result.candidates, key=lambda c: self._cid(c) != choice)
        return result.model_copy(
            update={
                "candidates": tuple(ordered),
                "method": ResolutionMethod.RANKER,
                "notes": (*result.notes, f"LLM suggested candidate {choice}; clinician selection still required"),
            }
        )

    @staticmethod
    def _cid(c: Candidate) -> str:
        return c.product_id or f"ingredient:{c.ingredient_id}"

    # -------------------------------------------------------------- S8 explanations

    def _verifier(self, kb: InMemoryKB) -> ExplanationVerifier:
        v = self._verifiers.get(kb.info.checksum)
        if v is None:
            self._verifiers = {kb.info.checksum: (v := ExplanationVerifier(kb))}
        return v

    async def explain(self, finding: Finding, language: Language, kb: InMemoryKB) -> Explanation:
        """Verified LLM explanation, or the template (never raises, never blocks beyond the timeout)."""
        if self._llm is None:
            return template_explanation(finding, language)
        payload: dict[str, Any] = explanation_input(finding)
        system, user = explanation_prompt(payload, language)
        try:
            raw = await self._llm.complete_json(
                system=system,
                user=user,
                schema=ExplanationOutput.model_json_schema(),
                timeout_s=self._s.explanation_timeout_s,
                max_tokens=500,
                task="explain",
            )
            out = ExplanationOutput.model_validate(raw)
        except (LLMUnavailableError, ValidationError) as exc:
            log.warning("llm_gateway.explain_fallback", error_type=type(exc).__name__)
            return template_explanation(finding, language)
        problems = self._verifier(kb).verify(finding, out, language)
        if problems:
            log.warning("llm_gateway.explanation_rejected", problems=len(problems), check=finding.check_code.value)
            return template_explanation(finding, language).model_copy(update={"verifier_rejections": tuple(problems)})
        return Explanation(
            finding_id=finding.id,
            source=ExplanationSource.LLM,
            language=language,
            summary=out.summary,
            rationale=out.rationale,
            management=out.management,
        )
