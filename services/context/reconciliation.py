"""S5 active-list reconciliation (pure, deterministic). Rules in ADR-0007; TODO(clinical-review).

1. **Normalise** every record (S4). **Group** records for the same medicine: by KB
   product when known; an ingredient-level record (e.g. a generic prescription) joins the
   one product group with exactly the same ingredient set, else forms its own group;
   unresolved records group by code, else by cleaned text.
2. **Classify** each record as evidence at ``as_of``:

   * request: positive if status active and validity end absent or ≥ as_of; terminal if
     completed / stopped / cancelled or the validity period has ended;
   * dispense: positive if completed and handed over ≤ as_of ≤ handed over + days supply +
     grace; terminal if completed and that coverage has ended;
   * statement: positive if active; terminal if completed / stopped / not-taken.

   Anything else (on-hold, draft, intended, unknown, a dispense without days supply) is
   *indeterminate*.
3. **Label** each group:

   * ``confirmed_active``: positive prescribed or dispensed evidence, with no terminal
     record dated after the latest such evidence;
   * ``likely_active``: positive evidence contradicted by a later terminal record, or
     patient-reported only;
   * ``unknown``: only indeterminate evidence (with or without terminal records);
   * ``historical``: only terminal evidence.

The evidence set records which sources (prescribed / dispensed / reported) support the label.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from services.context.mapping import MedRecord
from services.normalizer.models import NormalisationResult
from services.normalizer.normaliser import Normaliser
from services.normalizer.text import clean
from services.rule_engine.inputs import ActivityLabel, EvidenceSource, MedicationEntry

_SOURCE_EVIDENCE = {
    "request": EvidenceSource.PRESCRIBED,
    "dispense": EvidenceSource.DISPENSED,
    "statement": EvidenceSource.REPORTED,
}
_TERMINAL = {"request": {"completed", "stopped", "cancelled"}, "statement": {"completed", "stopped", "not-taken"}}
_EPOCH = dt.datetime(1900, 1, 1, tzinfo=dt.UTC)


class Evidence(StrEnum):
    """Classification of one record at ``as_of``."""

    POSITIVE = "positive"
    TERMINAL = "terminal"
    INDETERMINATE = "indeterminate"


@dataclass(frozen=True, slots=True)
class _Classified:
    record: MedRecord
    result: NormalisationResult
    evidence: Evidence


def classify(record: MedRecord, as_of: dt.datetime, grace_days: Decimal) -> Evidence:
    """Evidence class of a single record."""
    s = record.status
    if record.source == "request":
        if s == "active":
            if record.validity_end is not None and record.validity_end < as_of:
                return Evidence.TERMINAL
            return Evidence.POSITIVE
        return Evidence.TERMINAL if s in _TERMINAL["request"] else Evidence.INDETERMINATE
    if record.source == "dispense":
        if s != "completed" or record.date is None or record.date > as_of:
            return Evidence.INDETERMINATE
        if record.days_supply is None:
            return Evidence.INDETERMINATE
        covered_until = record.date + dt.timedelta(days=float(record.days_supply + grace_days))
        return Evidence.POSITIVE if covered_until >= as_of else Evidence.TERMINAL
    if s == "active":
        return Evidence.POSITIVE
    return Evidence.TERMINAL if s in _TERMINAL["statement"] else Evidence.INDETERMINATE


def label(items: list[_Classified]) -> tuple[ActivityLabel, frozenset[EvidenceSource]]:
    """Label + supporting evidence sources for one medicine group."""
    positive = [i for i in items if i.evidence is Evidence.POSITIVE]
    strong = [i for i in positive if i.record.source in ("request", "dispense")]
    terminal = [i for i in items if i.evidence is Evidence.TERMINAL]
    if positive:
        sources = frozenset(_SOURCE_EVIDENCE[i.record.source] for i in positive)
        if strong:
            latest_strong = max(i.record.date or _EPOCH for i in strong)
            contradicted = any((t.record.date or _EPOCH) > latest_strong for t in terminal)
            return (ActivityLabel.LIKELY_ACTIVE if contradicted else ActivityLabel.CONFIRMED_ACTIVE), sources
        return ActivityLabel.LIKELY_ACTIVE, sources
    present = frozenset(_SOURCE_EVIDENCE[i.record.source] for i in items)
    if any(i.evidence is Evidence.INDETERMINATE for i in items):
        return ActivityLabel.UNKNOWN, present
    return ActivityLabel.HISTORICAL, present


def _group_key(item: _Classified, product_by_ingredients: dict[tuple[str, ...], set[str]]) -> str:
    res = item.result
    if res.resolved and res.product_id:
        return f"p:{res.product_id}"
    if res.resolved:
        ings = tuple(sorted({c.ingredient_id for c in res.components}))
        products = product_by_ingredients.get(ings, set())
        return f"p:{next(iter(products))}" if len(products) == 1 else f"i:{'+'.join(ings)}"
    if item.record.code:
        return f"c:{item.record.code}"
    return f"t:{clean(item.record.text or item.record.reference)}"


def _when(i: _Classified) -> tuple[dt.datetime, str]:
    return (i.record.date or _EPOCH, i.record.reference)


def _groups(
    records: list[MedRecord], normaliser: Normaliser, as_of: dt.datetime, grace_days: Decimal
) -> list[list[_Classified]]:
    """Normalise, classify and group records into one list per medicine (steps 1–2)."""
    classified = [
        _Classified(r, normaliser.resolve(text=r.text, code=r.code), classify(r, as_of, grace_days)) for r in records
    ]
    product_by_ingredients: defaultdict[tuple[str, ...], set[str]] = defaultdict(set)
    for c in classified:
        if c.result.resolved and c.result.product_id:
            product_by_ingredients[tuple(sorted({x.ingredient_id for x in c.result.components}))].add(
                c.result.product_id
            )
    groups: defaultdict[str, list[_Classified]] = defaultdict(list)
    for c in classified:
        groups[_group_key(c, product_by_ingredients)].append(c)
    return list(groups.values())


def _entry(items: list[_Classified]) -> MedicationEntry:
    """One labelled entry for a group (step 3)."""
    activity, evidence = label(items)
    positive = [i for i in items if i.evidence is Evidence.POSITIVE]
    representative = max(positive or items, key=_when)
    # Dosage: latest request, else latest statement, else latest dispense.
    dosage_src = (
        max((i for i in items if i.record.source == "request"), key=_when, default=None)
        or max((i for i in items if i.record.source == "statement"), key=_when, default=None)
        or max(items, key=_when)
    )
    best = next((i for i in sorted(items, key=_when, reverse=True) if i.result.resolved), representative)
    rec = representative.record
    return MedicationEntry(
        entry_id=rec.reference,
        display=rec.text or rec.code or rec.reference,
        activity=activity,
        evidence=evidence,
        resolution=best.result.status,
        product_id=best.result.product_id,
        components=best.result.components,
        route=dosage_src.record.route or "unknown",  # never assume oral
        dosage=dosage_src.record.dosage,
    )


def reconcile(
    records: list[MedRecord], normaliser: Normaliser, as_of: dt.datetime, grace_days: Decimal
) -> tuple[MedicationEntry, ...]:
    """Records → one labelled :class:`MedicationEntry` per medicine (sorted by entry id)."""
    entries = [_entry(items) for items in _groups(records, normaliser, as_of, grace_days)]
    return tuple(sorted(entries, key=lambda e: e.entry_id))


@dataclass(frozen=True, slots=True)
class TimelineRecord:
    """One source record of a medicine, as S5 classified it (for the medication timeline)."""

    source: str
    reference: str
    status: str
    date: dt.datetime | None
    validity_end: dt.datetime | None
    days_supply: Decimal | None
    #: Dispense coverage end (handed over + days supply + grace), when computable.
    covered_until: dt.datetime | None
    classification: Evidence


@dataclass(frozen=True, slots=True)
class TimelineItem:
    """A reconciled medicine with the records its label rests on (records oldest first)."""

    entry: MedicationEntry
    records: tuple[TimelineRecord, ...]


def timeline(
    records: list[MedRecord], normaliser: Normaliser, as_of: dt.datetime, grace_days: Decimal
) -> tuple[TimelineItem, ...]:
    """Same grouping and labels as :func:`reconcile`, plus each group's dated records.

    ``covered_until`` uses the same grace period as the label, so the timeline shows
    exactly the evidence window the label was computed from.
    """
    out = []
    for items in _groups(records, normaliser, as_of, grace_days):
        recs = []
        for i in sorted(items, key=_when):
            r = i.record
            covered = None
            if r.source == "dispense" and r.date is not None and r.days_supply is not None:
                covered = r.date + dt.timedelta(days=float(r.days_supply + grace_days))
            recs.append(
                TimelineRecord(
                    source=r.source,
                    reference=r.reference,
                    status=r.status,
                    date=r.date,
                    validity_end=r.validity_end,
                    days_supply=r.days_supply,
                    covered_until=covered,
                    classification=i.evidence,
                )
            )
        out.append(TimelineItem(entry=_entry(items), records=tuple(recs)))
    return tuple(sorted(out, key=lambda t: t.entry.entry_id))
