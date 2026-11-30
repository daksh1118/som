"""Indian prescription shorthand (English + Hinglish) → structured values.

This is linguistic data, not clinical knowledge: it maps how a frequency is *written*
to what it *means* ("BD" → twice a day). It is shared by the rule-based extractor and the
extraction verifier, which accepts a number only if it appears in the text or is
implied by a phrase that appears in the text. TODO(language-review): extend with
department-specific shorthand.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Final

#: phrase → (frequency, period, period_unit). Matched as whole words, case-insensitive.
FREQUENCY_TERMS: Final[dict[str, tuple[int, int, str]]] = {
    "od": (1, 1, "d"),
    "qd": (1, 1, "d"),
    "once daily": (1, 1, "d"),
    "once a day": (1, 1, "d"),
    "daily": (1, 1, "d"),
    "hs": (1, 1, "d"),
    "at night": (1, 1, "d"),
    "bedtime": (1, 1, "d"),
    "bd": (2, 1, "d"),
    "bid": (2, 1, "d"),
    "twice daily": (2, 1, "d"),
    "twice a day": (2, 1, "d"),
    "tds": (3, 1, "d"),
    "tid": (3, 1, "d"),
    "thrice daily": (3, 1, "d"),
    "three times a day": (3, 1, "d"),
    "qid": (4, 1, "d"),
    "qds": (4, 1, "d"),
    "four times a day": (4, 1, "d"),
    "weekly": (1, 1, "wk"),
    "once a week": (1, 1, "wk"),
    # Hinglish
    "roz": (1, 1, "d"),
    "rozana": (1, 1, "d"),
    "din me ek baar": (1, 1, "d"),
    "raat ko": (1, 1, "d"),
    "subah": (1, 1, "d"),
    "din me do baar": (2, 1, "d"),
    "subah sham": (2, 1, "d"),
    "subah-sham": (2, 1, "d"),
    "din me teen baar": (3, 1, "d"),
    "din me char baar": (4, 1, "d"),
    "hafte me ek baar": (1, 1, "wk"),
}

#: "every N hours" phrasings: regex with one numeric group.
HOURLY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\bq\s?(\d{1,2})\s?h\b", re.I),
    re.compile(r"\bevery\s+(\d{1,2})\s*(?:hours?|hrs?|h)\b", re.I),
    re.compile(r"\b(\d{1,2})\s*(?:hourly|hrly)\b", re.I),
    re.compile(r"\bhar\s+(\d{1,2})\s+ghante\b", re.I),
)

#: "1-0-1" style (morning-noon-night counts).
TIMING_GRID: Final = re.compile(r"\b([0-2](?:\.5)?)\s*-\s*([0-2](?:\.5)?)\s*-\s*([0-2](?:\.5)?)\b")

PRN_TERMS: Final[tuple[str, ...]] = (
    "sos",
    "prn",
    "as needed",
    "as required",
    "if needed",
    "zarurat par",
    "zaroorat padne par",
    "jarurat par",
    "when required",
)

NUMBER_WORDS: Final[dict[str, Decimal]] = {
    "half": Decimal("0.5"),
    "aadhi": Decimal("0.5"),
    "one": Decimal(1),
    "ek": Decimal(1),
    "two": Decimal(2),
    "do": Decimal(2),
    "three": Decimal(3),
    "teen": Decimal(3),
    "four": Decimal(4),
    "char": Decimal(4),
    "chaar": Decimal(4),
    "five": Decimal(5),
    "paanch": Decimal(5),
    "seven": Decimal(7),
    "saat": Decimal(7),
    "ten": Decimal(10),
    "das": Decimal(10),
}

#: Dose-form words → UCUM count/volume unit (with the volume per word for spoons).
DOSE_UNIT_WORDS: Final[dict[str, tuple[str, Decimal]]] = {
    "tab": ("{tablet}", Decimal(1)),
    "tabs": ("{tablet}", Decimal(1)),
    "tablet": ("{tablet}", Decimal(1)),
    "tablets": ("{tablet}", Decimal(1)),
    "goli": ("{tablet}", Decimal(1)),
    "cap": ("{capsule}", Decimal(1)),
    "caps": ("{capsule}", Decimal(1)),
    "capsule": ("{capsule}", Decimal(1)),
    "capsules": ("{capsule}", Decimal(1)),
    "tsp": ("mL", Decimal(5)),
    "teaspoon": ("mL", Decimal(5)),
    "chammach": ("mL", Decimal(5)),
    "chamach": ("mL", Decimal(5)),
}

UNIT_WORDS: Final[dict[str, str]] = {
    "mg": "mg",
    "mcg": "ug",
    "ug": "ug",
    "g": "g",
    "gm": "g",
    "ml": "mL",
    "iu": "[iU]",
    "units": "[iU]",
}

ROUTE_WORDS: Final[dict[str, str]] = {
    "oral": "oral",
    "po": "oral",
    "orally": "oral",
    "by mouth": "oral",
    "iv": "intravenous",
    "im": "intramuscular",
    "sc": "subcutaneous",
    "topical": "topical",
    "sublingual": "sublingual",
    "sl": "sublingual",
    "muh se": "oral",
}

DURATION: Final = re.compile(r"\b(?:x|for|×)?\s*(\d{1,3})\s*(?:days?|din|d)\b(?!\s+me\b)", re.I)
WEEKS: Final = re.compile(r"\b(?:x|for)?\s*(\d{1,2})\s*(?:weeks?|hafte|hafta)\b", re.I)


def has_term(text: str, term: str) -> bool:
    """Whole-word / whole-phrase match (case-insensitive)."""
    return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text, re.IGNORECASE) is not None


def implied_numbers(text: str) -> set[Decimal]:
    """Every number the text states or implies through shorthand (for the verifier)."""
    out: set[Decimal] = {Decimal(m).normalize() for m in re.findall(r"\d+(?:\.\d+)?", text)}
    low = text.lower()
    for word, value in NUMBER_WORDS.items():
        if has_term(low, word):
            out.add(value.normalize())
    for term, (freq, period, _unit) in FREQUENCY_TERMS.items():
        if has_term(low, term):
            out.update({Decimal(freq), Decimal(period)})
    for m in TIMING_GRID.finditer(text):
        parts = [Decimal(x) for x in m.groups()]
        out.add(Decimal(sum(1 for p in parts if p > 0)))
        out.update(p.normalize() for p in parts if p > 0)
    for word, (_u, vol) in DOSE_UNIT_WORDS.items():
        if has_term(low, word):
            out.add(vol)
    if WEEKS.search(text):
        out.update(Decimal(int(m) * 7) for m in WEEKS.findall(text))
    out.add(Decimal(1))  # "1" is implied by any singular dose / period ("a tablet", "per day")
    return out


def implied_units(text: str) -> set[str]:
    """UCUM units the text states or implies."""
    low = text.lower()
    units = {u for w, u in UNIT_WORDS.items() if re.search(rf"\d\s*{re.escape(w)}\b|\b{re.escape(w)}\b", low)}
    units |= {u for w, (u, _v) in DOSE_UNIT_WORDS.items() if has_term(low, w)}
    units |= prefix_forms(text)[0]
    return units


#: Dose-form prefix at the start of an order line ("Tab", "T.", "Cap", "C.", "Syp").
LINE_PREFIX: Final = re.compile(
    r"^\s*(?:\d+[.)]\s*)?(tab|tabs|tablet|t|cap|caps|capsule|c|syp|syrup|susp)\.?\s+", re.IGNORECASE | re.MULTILINE
)
_PREFIX_FORM: Final[dict[str, str | None]] = {"tab": "{tablet}", "tabs": "{tablet}", "tablet": "{tablet}",
                                              "t": "{tablet}", "cap": "{capsule}", "caps": "{capsule}",
                                              "capsule": "{capsule}", "c": "{capsule}", "syp": None, "syrup": None,
                                              "susp": None}


def prefix_forms(text: str) -> tuple[set[str], bool]:
    """(count units implied by line prefixes, whether any prefix implies the oral route)."""
    units: set[str] = set()
    oral = False
    for m in LINE_PREFIX.finditer(text):
        oral = True
        unit = _PREFIX_FORM[m.group(1).lower()]
        if unit:
            units.add(unit)
    return units, oral
