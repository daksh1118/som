"""Text clean-up for product and ingredient matching.

Only *presentation* noise is removed (dose-form prefixes such as "Tab", whitespace,
case). Strength numbers are kept and compared, because "Synthamol 500" and
"Synthamol 650" are different products.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

#: Leading dose-form tokens common on Indian prescriptions (configurable at construction).
DEFAULT_FORM_PREFIXES: tuple[str, ...] = (
    "tab", "tabs", "tablet", "tablets", "cap", "caps", "capsule", "capsules", "syp", "syrup",
    "susp", "suspension", "inj", "injection", "drops", "oint", "cream", "gel",
)

_NUMBER = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\d])")
_STRENGTH_TAIL = re.compile(
    r"^(?P<name>.*?)\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mg|g|mcg|ug|µg|ml|iu)\b\s*$", re.IGNORECASE
)
_SPACES = re.compile(r"\s+")


def clean(text: str, prefixes: tuple[str, ...] = DEFAULT_FORM_PREFIXES) -> str:
    """Lower-case, collapse whitespace, drop a leading dose-form token ("Tab." etc.)."""
    t = _SPACES.sub(" ", text.strip().lower())
    head, _, rest = t.partition(" ")
    if rest and head.rstrip(".") in prefixes:
        t = rest
    return t


def numbers(text: str) -> frozenset[Decimal]:
    """Normalised numbers appearing in ``text`` ("500", "500.0" → 500)."""
    return frozenset(Decimal(m).normalize() for m in _NUMBER.findall(text))


@dataclass(frozen=True, slots=True)
class ParsedGeneric:
    """``<ingredient name> [<value> <unit>]`` split out of free text."""

    name: str
    strength_value: Decimal | None
    strength_unit: str | None


def parse_generic(cleaned: str) -> ParsedGeneric:
    """Split a trailing strength ("paracetamol 650 mg") from an ingredient name."""
    m = _STRENGTH_TAIL.match(cleaned)
    if not m or not m.group("name"):
        return ParsedGeneric(cleaned, None, None)
    return ParsedGeneric(m.group("name").strip(), Decimal(m.group("value")), m.group("unit").lower())
