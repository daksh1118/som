"""Shared helpers for check implementations (pure functions only)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from knowledge_base.domain import Severity
from knowledge_base.memory import InMemoryKB
from services.common.hashing import sha256_hex
from services.normalizer.models import ResolutionStatus
from services.rule_engine.inputs import EngineInput, MedicationEntry
from services.rule_engine.policy import CheckPolicy
from services.rule_engine.results import CHECK_NAMES, CheckCode, CheckResult, CheckStatus, Finding, FindingMedicine

SUMMARY_MAX = 140


@dataclass(frozen=True, slots=True)
class MedScope:
    """The medicines a medication-list check covers, plus why coverage may be incomplete."""

    meds: tuple[MedicationEntry, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CheckContext:
    """Everything a check may read. ``scope`` is computed once per evaluation."""

    inp: EngineInput
    kb: InMemoryKB
    policy: CheckPolicy
    scope: MedScope

    @classmethod
    def build(cls, inp: EngineInput, kb: InMemoryKB, policy: CheckPolicy) -> CheckContext:
        """Create a context with the medication scope precomputed."""
        return cls(inp, kb, policy, compute_scope(inp, policy))


class Check(Protocol):
    """A check is a pure function from context to result."""

    def __call__(self, ctx: CheckContext) -> CheckResult:
        """Evaluate."""
        ...


HISTORY_UNAVAILABLE = "Patient history unavailable: only the draft orders were checked."


def compute_scope(inp: EngineInput, policy: CheckPolicy) -> MedScope:
    """Current medicines (per policy labels), minus records superseded by a renewal.

    Unresolved medicines are excluded and reported. Missing patient history is reported.
    ``meds`` is sorted by entry_id (deterministic, independent of input order).
    """
    labels = set(policy.current_activity_labels)
    current = [m for m in inp.medications if m.activity in labels]
    superseded = {m.replaces for m in current if m.replaces}
    current = [m for m in current if m.entry_id not in superseded]
    resolved = [m for m in current if m.resolution is ResolutionStatus.RESOLVED and m.components]
    unresolved = [m for m in current if not (m.resolution is ResolutionStatus.RESOLVED and m.components)]
    reasons: list[str] = []
    if unresolved:
        ids = ", ".join(sorted(m.entry_id for m in unresolved))
        reasons.append(f"{len(unresolved)} medicine(s) not mapped to the knowledge base and not checked: {ids}")
    if not inp.patient.history_available:
        reasons.append(HISTORY_UNAVAILABLE)
    return MedScope(tuple(sorted(resolved, key=lambda m: m.entry_id)), tuple(reasons))


def med_scope(ctx: CheckContext) -> MedScope:
    """The precomputed medication scope of this evaluation."""
    return ctx.scope


def summary(text: str) -> str:
    """Clamp a summary to the card limit (< 140 chars) without splitting mid-word."""
    if len(text) <= SUMMARY_MAX:
        return text
    cut = text[: SUMMARY_MAX - 1].rsplit(" ", 1)[0]
    return cut + "…"


def ingredient_name(kb: InMemoryKB, ingredient_id: str) -> str:
    """Display name of an ingredient (falls back to its id)."""
    ing = kb.ingredients.get(ingredient_id)
    return ing.name if ing else ingredient_id


def make_finding(
    code: CheckCode,
    kind: str,
    severity: Severity,
    text: str,
    meds: Iterable[MedicationEntry],
    ingredient_ids: Iterable[str],
    rule_ref: str,
    source_ref: str,
    details: dict[str, Any] | None = None,
) -> Finding:
    """Build a finding with a deterministic id."""
    med_list = sorted({m.entry_id: m for m in meds}.values(), key=lambda m: m.entry_id)
    ings = tuple(sorted(set(ingredient_ids)))
    # Unit/record separators cannot occur in ids, so the joined form is unambiguous (and far
    # cheaper than canonical JSON on the hot path).
    fid = sha256_hex("\x1e".join((code.value, kind, rule_ref, "\x1f".join(m.entry_id for m in med_list),
                                    "\x1f".join(ings))))
    text = summary(text)
    if len(text) > SUMMARY_MAX:  # pragma: no cover - summary() guarantees this; kept as an explicit invariant
        raise ValueError("finding summary exceeds card limit")
    # model_construct: every field is produced here from already-validated, statically typed
    # values. Re-validating ~300 objects per check was the largest cost on the 20 ms path.
    # API serialisation validates on the way out.
    return Finding.model_construct(
        id=fid[:24],
        check_code=code,
        kind=kind,
        severity=severity,
        summary=text,
        medicines=tuple(
            FindingMedicine.model_construct(entry_id=m.entry_id, display=m.display, activity=m.activity)
            for m in med_list
        ),
        ingredient_ids=ings,
        rule_ref=rule_ref,
        source_ref=source_ref,
        details=details or {},
    )


def result(code: CheckCode, findings: Iterable[Finding], reasons: Iterable[str] = (), *,
           not_performed: bool = False, notes: Iterable[str] = ()) -> CheckResult:
    """Assemble a result. Status is PARTIAL when reasons exist, unless ``not_performed``."""
    rs = tuple(reasons)
    fs = tuple(sorted({f.id: f for f in findings}.values(), key=lambda f: (f.severity.rank, f.id)))
    if not_performed:
        if not rs:
            raise ValueError("NOT_PERFORMED requires a reason")
        status = CheckStatus.NOT_PERFORMED
    else:
        status = CheckStatus.PARTIAL if rs else CheckStatus.PERFORMED
    return CheckResult(code=code, name=CHECK_NAMES[code], status=status, findings=fs, reasons=rs, notes=tuple(notes))
