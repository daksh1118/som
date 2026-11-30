"""Deterministic order parser for prescription shorthand (fallback when the LLM is down; eval baseline).

It handles one order per line or ``;`` segment, e.g.::

    Tab Synthamol 500 1-0-1 x 5 days
    Synfarin 5mg OD
    Syp Synthamol Suspension 10 ml BD SOS
    Synbrufen 400 din me teen baar khane ke baad 3 din

Unparseable fields stay ``None``. The result is always a *draft* for the doctor to confirm.
"""

from __future__ import annotations

import re
from decimal import Decimal

from services.llm_gateway.models import ExtractedOrder
from services.llm_gateway.vocabulary import (
    DOSE_UNIT_WORDS,
    DURATION,
    FREQUENCY_TERMS,
    HOURLY_PATTERNS,
    NUMBER_WORDS,
    PRN_TERMS,
    ROUTE_WORDS,
    TIMING_GRID,
    WEEKS,
    has_term,
)

_PREFIX = re.compile(
    r"^\s*(?:\d+[.)]\s*)?(tab|tabs|tablet|t|cap|caps|capsule|c|syp|syrup|susp|inj|injection)\.?\s+", re.I
)
_PREFIX_UNIT = {
    "tab": "{tablet}",
    "tabs": "{tablet}",
    "tablet": "{tablet}",
    "t": "{tablet}",
    "cap": "{capsule}",
    "caps": "{capsule}",
    "capsule": "{capsule}",
    "c": "{capsule}",
}
_NUMBERING = re.compile(r"^\s*\d+[.)]\s*")
_STRENGTH = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|mcg|ug|gm|g|iu)\b", re.I)
_NUM_WORD = "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))
_DOSE = re.compile(
    rf"\b(\d+(?:\.\d+)?|{_NUM_WORD})\s*(tabs?|tablets?|goli|caps?|capsules?|ml|tsp|teaspoon|chamm?ach)\b", re.I
)
_TIMES = re.compile(rf"\b(\d|{_NUM_WORD})\s*(?:times|baar|bar)\s*(?:a|per|ek)?\s*(?:day|din)\b", re.I)
_DIN_ME = re.compile(rf"\bdin\s+me\s+(\d|{_NUM_WORD})\s+(?:baar|bar)\b", re.I)
_UNITS = {"mg": "mg", "mcg": "ug", "ug": "ug", "g": "g", "gm": "g", "iu": "[iU]"}


def _num(token: str) -> Decimal:
    t = token.lower()
    return NUMBER_WORDS[t] if t in NUMBER_WORDS else Decimal(t)


def _first_cue(seg: str) -> int:
    """Index where the drug name ends: the first dosing cue."""
    positions = [len(seg)]
    for rx in (_STRENGTH, _DOSE, TIMING_GRID, _TIMES, _DIN_ME, DURATION, WEEKS, *HOURLY_PATTERNS):
        m = rx.search(seg)
        if m:
            positions.append(m.start())
    low = seg.lower()
    for term in (*FREQUENCY_TERMS, *PRN_TERMS, *ROUTE_WORDS):
        m = re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", low)
        if m and m.start() > 0:
            positions.append(m.start())
    return min(positions)


def parse_segment(segment: str) -> ExtractedOrder | None:  # noqa: PLR0912, PLR0915
    """Parse one order; None if no drug name is found."""
    seg = _NUMBERING.sub("", segment.strip())
    prefix_unit = None
    route = None
    m = _PREFIX.match(seg)
    if m:
        word = m.group(1).lower()
        prefix_unit = _PREFIX_UNIT.get(word)
        route = "oral" if word in _PREFIX_UNIT or word in ("syp", "syrup", "susp") else None
        seg = seg[m.end() :]
    cut = _first_cue(seg)
    drug = seg[:cut].strip(" ,-:")
    rest = seg[cut:]
    if not re.search(r"[A-Za-z]{3,}", drug):
        return None

    strength_value = strength_unit = None
    sm = _STRENGTH.search(rest)
    if sm:
        strength_value, strength_unit = Decimal(sm.group(1)), _UNITS[sm.group(2).lower()]

    dose_value = dose_unit = None
    dm = _DOSE.search(rest)
    if dm:
        unit_word = dm.group(2).lower()
        if unit_word == "ml":
            dose_value, dose_unit = _num(dm.group(1)), "mL"
        elif unit_word in ("tsp", "teaspoon", "chammach", "chamach"):
            dose_value, dose_unit = _num(dm.group(1)) * DOSE_UNIT_WORDS[unit_word][1], "mL"
        else:
            dose_value, dose_unit = _num(dm.group(1)), DOSE_UNIT_WORDS.get(unit_word, ("{tablet}", 0))[0]

    frequency = period = period_unit = None
    gm = TIMING_GRID.search(rest)
    if gm:
        parts = [Decimal(x) for x in gm.groups()]
        nonzero = [p for p in parts if p > 0]
        frequency, period, period_unit = len(nonzero), Decimal(1), "d"
        if dose_value is None and nonzero and len(set(nonzero)) == 1:
            dose_value, dose_unit = nonzero[0], prefix_unit
    if frequency is None:
        for rx in HOURLY_PATTERNS:
            hm = rx.search(rest)
            if hm:
                frequency, period, period_unit = 1, Decimal(hm.group(1)), "h"
                break
    if frequency is None:
        tm = _TIMES.search(rest) or _DIN_ME.search(rest)
        if tm:
            frequency, period, period_unit = int(_num(tm.group(1))), Decimal(1), "d"
    if frequency is None:
        for term in sorted(FREQUENCY_TERMS, key=len, reverse=True):
            if has_term(rest, term):
                f, p, u = FREQUENCY_TERMS[term]
                frequency, period, period_unit = f, Decimal(p), u
                break

    as_needed = any(has_term(rest, t) for t in PRN_TERMS)
    duration = None
    wm = WEEKS.search(rest)
    dur = DURATION.search(rest)
    if dur:
        duration = int(dur.group(1))
    elif wm:
        duration = int(wm.group(1)) * 7
    for word, r in sorted(ROUTE_WORDS.items(), key=lambda kv: -len(kv[0])):
        if has_term(rest, word):
            route = r
            break
    if dose_value is None and prefix_unit and frequency is not None:
        dose_value, dose_unit = Decimal(1), prefix_unit
    return ExtractedOrder(
        drug_text=drug[:120],
        strength_value=strength_value,
        strength_unit=strength_unit,
        dose_value=dose_value,
        dose_unit=dose_unit,
        frequency=frequency,
        period=period,
        period_unit=period_unit,  # type: ignore[arg-type]
        as_needed=as_needed,
        duration_days=duration if duration and duration <= 365 else None,
        route=route,
    )


def extract(text: str) -> list[ExtractedOrder]:
    """All orders in ``text`` (one per line / ``;``)."""
    out = []
    for segment in re.split(r"[\n;]+", text):
        if segment.strip():
            order = parse_segment(segment)
            if order is not None:
                out.append(order)
    return out[:10]
