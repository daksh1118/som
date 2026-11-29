"""Property tests for S5 reconciliation."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal as D

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from knowledge_base.memory import InMemoryKB
from services.context.mapping import MedRecord
from services.context.reconciliation import reconcile
from services.normalizer.normaliser import Normaliser
from services.rule_engine.inputs import ActivityLabel

AS_OF = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)
PROFILE = settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])

records = st.builds(
    lambda source, status, days, supply, i: MedRecord(
        source=source, reference=f"{source}/{i}", status=status, text="Synfarin 5",
        date=AS_OF - dt.timedelta(days=days), days_supply=D(supply) if supply is not None else None),
    st.sampled_from(["request", "dispense", "statement"]),
    st.sampled_from(["active", "completed", "stopped", "on-hold", "unknown", "not-taken", "intended", "cancelled"]),
    st.integers(0, 400),
    st.one_of(st.none(), st.integers(1, 90)),
    st.integers(0, 10_000),
)


@PROFILE
@given(st.lists(records, min_size=1, max_size=8, unique_by=lambda r: r.reference), st.randoms(use_true_random=False))
def test_reconciliation_is_order_independent(kb: InMemoryKB, recs: list[MedRecord], rnd: object) -> None:
    norm = Normaliser(kb)
    shuffled = list(recs)
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]
    assert reconcile(recs, norm, AS_OF, D(30)) == reconcile(shuffled, norm, AS_OF, D(30))


@PROFILE
@given(st.lists(records, min_size=0, max_size=6, unique_by=lambda r: r.reference))
def test_a_current_prescription_is_never_historical_or_unknown(kb: InMemoryKB, recs: list[MedRecord]) -> None:
    current = MedRecord(source="request", reference="request/current", status="active", text="Synfarin 5",
                        date=AS_OF)
    (entry,) = reconcile([*recs, current], Normaliser(kb), AS_OF, D(30))
    assert entry.activity in (ActivityLabel.CONFIRMED_ACTIVE, ActivityLabel.LIKELY_ACTIVE)


@PROFILE
@given(st.lists(records, min_size=1, max_size=6, unique_by=lambda r: r.reference))
def test_one_entry_per_medicine_with_evidence(kb: InMemoryKB, recs: list[MedRecord]) -> None:
    (entry,) = reconcile(recs, Normaliser(kb), AS_OF, D(30))
    if entry.activity in (ActivityLabel.CONFIRMED_ACTIVE, ActivityLabel.LIKELY_ACTIVE, ActivityLabel.HISTORICAL):
        assert entry.evidence
