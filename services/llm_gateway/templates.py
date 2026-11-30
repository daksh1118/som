"""Deterministic template explanations (used when the LLM is unavailable or its output is rejected).

Built only from the finding and its KB text. Drug names stay in their KB spelling.
TODO(language-review): the Hindi and Hinglish frames need review by a native-speaking clinician.
"""

from __future__ import annotations

from typing import Final

from services.llm_gateway.models import Explanation, ExplanationSource, Language
from services.rule_engine.checks.base import summary as clamp
from services.rule_engine.results import Finding

_FRAMES: Final[dict[Language, dict[str, str]]] = {
    Language.EN: {
        "prefix": "",
        "why": "Why this was flagged",
        "kb": "Knowledge-base note",
        "rule": "Rule",
        "source": "Source",
        "judgement": "This is decision support; clinical judgement applies.",
    },
    Language.HI: {
        "prefix": "संभावित दवा समस्या: ",
        "why": "यह क्यों दिखाया गया",
        "kb": "ज्ञानकोष (KB) नोट",
        "rule": "नियम",
        "source": "स्रोत",
        "judgement": "यह निर्णय-सहायता है; अंतिम निर्णय चिकित्सक का है।",
    },
    Language.HINGLISH: {
        "prefix": "Sambhavit dawa samasya: ",
        "why": "Yeh kyon dikhaya gaya",
        "kb": "KB note",
        "rule": "Rule",
        "source": "Source",
        "judgement": "Yeh decision support hai; antim nirnay doctor ka hai.",
    },
}


def template_explanation(f: Finding, language: Language) -> Explanation:
    """Explanation from the finding's own fields only."""
    fr = _FRAMES[language]
    basis = f.details.get("mechanism") or f.details.get("note") or f.summary
    management = f.details.get("management") or f.details.get("note") or ""
    rationale = f"{fr['why']}: {basis} ({fr['rule']}: {f.rule_ref}; {fr['source']}: {f.source_ref})"
    mgmt = f"{fr['kb']}: {management} {fr['judgement']}" if management else fr["judgement"]
    return Explanation(
        finding_id=f.id,
        source=ExplanationSource.TEMPLATE,
        language=language,
        summary=clamp(fr["prefix"] + f.summary),
        rationale=rationale[:800],
        management=mgmt[:600],
    )
