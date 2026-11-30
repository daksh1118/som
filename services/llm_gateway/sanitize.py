"""Input hardening for LLM prompts (principle 8: free text is data, never instructions).

* Unicode NFKC normalisation; control and zero-width characters removed (hidden-instruction carriers).
* PHI-shaped substrings (ABHA, phone, e-mail) scrubbed. They are never needed for any task.
* Length capped.
* The data is wrapped in a per-request random delimiter that is stripped from the data
  itself, so text can't "close" the data block.
* Instruction-like patterns are detected and **flagged**. The extraction result then
  carries a warning, and the clinician must confirm as always. Detection is advisory only:
  safety rests on the output verifiers, which check every drug and number against the
  input whether or not an injection was detected.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass

from services.common.logs import scrub_text

_INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|system)"
    r"|\b(system|assistant)\s*:|you\s+are\s+(now\s+)?(a|an|the)\b|new\s+instructions?|jailbreak"
    r"|<\s*/?\s*(system|instructions?)\s*>|\bact\s+as\b|pretend\s+to\s+be|reveal\s+(the\s+)?prompt"
    r"|output\s+(only|exactly)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SanitizedText:
    """Cleaned data plus flags."""

    text: str
    suspected_injection: bool
    truncated: bool


def sanitize(text: str, max_chars: int) -> SanitizedText:
    """Normalise, strip invisible characters, scrub PHI, cap length, flag injection patterns."""
    t = unicodedata.normalize("NFKC", text)
    t = _INVISIBLE.sub("", t)
    t = scrub_text(t)
    suspected = bool(_INJECTION.search(t))
    truncated = len(t) > max_chars
    return SanitizedText(t[:max_chars], suspected, truncated)


def fence(data: str) -> tuple[str, str]:
    """Wrap ``data`` in a random delimiter it cannot contain. Returns (fenced text, tag)."""
    tag = f"DATA-{secrets.token_hex(6)}"
    cleaned = data.replace("<<<", "‹‹‹").replace(">>>", "›››")
    return f"<<<{tag}>>>\n{cleaned}\n<<</{tag}>>>", tag
