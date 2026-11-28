"""Rule-engine outputs.

The key safety property (design principle 3): an :class:`EngineResult` can only be read
as "no problems found" when **every** check in the catalogue has status ``PERFORMED`` and
produced no findings. :attr:`EngineResult.complete` is the only correct test for that.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from knowledge_base.domain import Severity
from services.rule_engine.inputs import ActivityLabel


class CheckCode(StrEnum):
    """The check catalogue (specification §SCOPE)."""

    C01 = "C01"
    C02 = "C02"
    C03 = "C03"
    C04 = "C04"
    C05 = "C05"
    C06 = "C06"
    C07 = "C07"
    C08 = "C08"
    C09 = "C09"
    C10 = "C10"
    C11 = "C11"
    C12 = "C12"
    C13 = "C13"
    C14 = "C14"


CHECK_NAMES: dict[CheckCode, str] = {
    CheckCode.C01: "Therapeutic duplication",
    CheckCode.C02: "Drug–drug interaction",
    CheckCode.C03: "Drug–allergy",
    CheckCode.C04: "Drug–disease contraindication",
    CheckCode.C05: "Renal dose check",
    CheckCode.C06: "Hepatic dose check",
    CheckCode.C07: "Dose-range check",
    CheckCode.C08: "Older-adult criteria",
    CheckCode.C09: "Anticholinergic burden",
    CheckCode.C10: "QT-prolongation burden",
    CheckCode.C11: "Lab–drug checks",
    CheckCode.C12: "Pregnancy / lactation",
    CheckCode.C13: "Antimicrobial stewardship",
    CheckCode.C14: "Polypharmacy burden",
}


class CheckStatus(StrEnum):
    """Whether a check ran over all, some or none of what it should cover."""

    PERFORMED = "performed"
    PARTIAL = "partial"
    NOT_PERFORMED = "not_performed"


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FindingMedicine(_Out):
    """A medicine involved in a finding, with its reconciliation label."""

    entry_id: str
    display: str
    activity: ActivityLabel


class Finding(_Out):
    """One potential medication-related problem.

    ``id`` is a deterministic hash of (check, kind, rule, medicines, ingredients), so the
    same problem has the same id across re-runs (used for de-duplication, overrides and
    "new or worsened" detection).
    """

    id: str
    check_code: CheckCode
    kind: str
    severity: Severity
    summary: str = Field(max_length=140)
    medicines: tuple[FindingMedicine, ...]
    ingredient_ids: tuple[str, ...]
    rule_ref: str
    source_ref: str
    details: dict[str, Any] = Field(default_factory=dict)


class CheckResult(_Out):
    """Outcome of one check."""

    code: CheckCode
    name: str
    status: CheckStatus
    findings: tuple[Finding, ...] = ()
    #: Why the check is NOT_PERFORMED / PARTIAL (must be non-empty in those cases).
    reasons: tuple[str, ...] = ()
    #: Context the clinician should see even when PERFORMED (e.g. "no allergy records on file").
    notes: tuple[str, ...] = ()


class EngineResult(_Out):
    """Full rule-engine output, stamped for reproducibility."""

    engine_version: str
    policy_version: str
    policy_checksum: str
    kb_release_id: str
    kb_version: str
    kb_checksum: str
    kb_synthetic: bool
    input_hash: str
    checks: tuple[CheckResult, ...]

    @property
    def findings(self) -> tuple[Finding, ...]:
        """All findings, most severe first, then by check code and id."""
        return tuple(sorted((f for c in self.checks for f in c.findings),
                            key=lambda f: (f.severity.rank, f.check_code.value, f.id)))

    @property
    def complete(self) -> bool:
        """True only if every catalogue check was fully performed."""
        return all(c.status is CheckStatus.PERFORMED for c in self.checks) and len(self.checks) == len(CheckCode)

    @property
    def may_state_no_problems(self) -> bool:
        """The *only* condition under which a UI may say "no problems found"."""
        return self.complete and not self.findings

    def check(self, code: CheckCode) -> CheckResult:
        """Result of one check."""
        return next(c for c in self.checks if c.code is code)
