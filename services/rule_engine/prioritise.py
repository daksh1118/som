"""S7 prioritisation: final severity, tier, de-duplication groups and override suppression (pure).

``final_severity = base severity`` escalated by policy modifiers (e.g. age ≥ 80, eGFR < 30)
for the checks they apply to. Escalation is capped at ``escalation_cap`` (major), so the
engine never turns anything into a contraindication on its own.

Tier (specification §S7, plus the alert-fatigue rules in the policy):

* ``interruptive``: final contraindicated, or final major with every involved medicine
  confirmed-active or draft; and at least one medicine is a draft
  (``interruptive_requires_draft``), except that contraindicated findings among existing
  medicines may still interrupt (``interrupt_existing_contraindicated``);
* ``passive``: other major / moderate findings;
* ``info``: minor findings;
* ``suppressed``: the same clinician overrode the same problem (``suppression_key``) for
  this patient within the suppression window. It is kept and persisted, never shown as an
  interruption.

De-duplication: findings about the same set of medicines and ingredients form one
``group``. The most severe is the group's primary and is the only one turned into a card.
The others are attached to it, so nothing is hidden.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from knowledge_base.domain import Severity
from services.common.hashing import sha256_hex
from services.rule_engine.checks.c05_renal import current_egfr
from services.rule_engine.inputs import ActivityLabel, EngineInput
from services.rule_engine.policy import CheckPolicy
from services.rule_engine.results import EngineResult, Finding

_ORDER = [Severity.MINOR, Severity.MODERATE, Severity.MAJOR, Severity.CONTRAINDICATED]


class Tier(StrEnum):
    """Presentation tier."""

    INTERRUPTIVE = "interruptive"
    PASSIVE = "passive"
    INFO = "info"
    SUPPRESSED = "suppressed"


class Alert(BaseModel):
    """A finding after prioritisation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    finding_id: str
    suppression_key: str
    base_severity: Severity
    final_severity: Severity
    tier: Tier
    modifiers: tuple[str, ...] = ()
    group_id: str
    primary: bool
    related_finding_ids: tuple[str, ...] = ()


def suppression_key(f: Finding) -> str:
    """Identity of a *problem*, independent of entry ids (a re-drafted order is the same problem)."""
    return sha256_hex("\x1e".join((f.check_code.value, f.kind, f.rule_ref,
                                   "\x1f".join(f.ingredient_ids))))[:24]


def _escalate(sev: Severity, steps: int, cap: Severity) -> Severity:
    if sev is Severity.CONTRAINDICATED:
        return sev
    idx = min(_ORDER.index(sev) + steps, max(_ORDER.index(cap), _ORDER.index(sev)))
    return _ORDER[idx]


def _modifiers(policy: CheckPolicy, inp: EngineInput) -> list[tuple[str, frozenset[str]]]:
    """Active modifiers for this patient: (name, checks it applies to)."""
    active: list[tuple[str, frozenset[str]]] = []
    age = inp.patient.age_years
    egfr: Decimal | None = None
    egfr_known = False
    for m in policy.prioritisation.modifiers:
        if m.condition == "age_gte":
            hit = age is not None and age >= m.threshold.value
        else:
            if not egfr_known:
                egfr, egfr_known = current_egfr(inp, policy), True
            hit = egfr is not None and egfr < m.threshold.value
        if hit:
            active.append((m.name, frozenset(m.applies_to_checks)))
    return active


def _tier(policy: CheckPolicy, f: Finding, final: Severity) -> Tier:
    pol = policy.prioritisation
    if f.check_code.value in pol.info_only_checks:
        return Tier.INFO  # contextual information, never an interruption (e.g. C14)
    labels = {m.activity for m in f.medicines}
    has_draft = ActivityLabel.DRAFT in labels
    if final is Severity.CONTRAINDICATED and (has_draft or pol.interrupt_existing_contraindicated
                                              or not pol.interruptive_requires_draft):
        return Tier.INTERRUPTIVE
    if (final is Severity.MAJOR and labels <= set(pol.interruptive_labels)
            and (has_draft or not pol.interruptive_requires_draft)):
        return Tier.INTERRUPTIVE
    if final in (Severity.MAJOR, Severity.MODERATE, Severity.CONTRAINDICATED):
        return Tier.PASSIVE
    return Tier.INFO


def prioritise(result: EngineResult, inp: EngineInput, policy: CheckPolicy,
               overridden_keys: Iterable[str] = ()) -> tuple[Alert, ...]:
    """Prioritise every finding of ``result``. ``overridden_keys`` come from recent overrides
    by the same clinician for the same patient (looked up by the caller)."""
    suppressed = set(overridden_keys)
    mods = _modifiers(policy, inp)
    pol = policy.prioritisation
    staged: list[tuple[Finding, Severity, tuple[str, ...], str, Tier]] = []
    for f in result.findings:
        applied = tuple(name for name, checks in mods if f.check_code.value in checks)
        final = _escalate(f.severity, len(applied), pol.escalation_cap) if applied else f.severity
        key = suppression_key(f)
        tier = Tier.SUPPRESSED if key in suppressed else _tier(policy, f, final)
        staged.append((f, final, applied, key, tier))

    groups: defaultdict[str, list[int]] = defaultdict(list)
    for i, (f, *_rest) in enumerate(staged):
        gid = sha256_hex("\x1e".join(("\x1f".join(sorted(m.entry_id for m in f.medicines)),
                                      "\x1f".join(f.ingredient_ids))))[:16]
        groups[gid].append(i)
    tier_rank = {Tier.INTERRUPTIVE: 0, Tier.PASSIVE: 1, Tier.INFO: 2, Tier.SUPPRESSED: 3}
    alerts: dict[int, Alert] = {}
    for gid, members in groups.items():
        ranked = sorted(members, key=lambda i: (tier_rank[staged[i][4]], staged[i][1].rank, staged[i][0].id))
        primary = ranked[0]
        for i in members:
            f, final, applied, key, tier = staged[i]
            alerts[i] = Alert(
                finding_id=f.id, suppression_key=key, base_severity=f.severity, final_severity=final, tier=tier,
                modifiers=applied, group_id=gid, primary=i == primary,
                related_finding_ids=tuple(staged[j][0].id for j in ranked if j != i) if i == primary else (),
            )
    return tuple(alerts[i] for i in range(len(staged)))
