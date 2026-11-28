"""Commercial KB adapter stub (FDB / Medi-Span / Lexicomp / Micromedex / DrugBank).

The concrete vendor is a procurement decision (see docs/phase-reports/phase-1.md, decisions
needed). Each vendor implementation subclasses :class:`CommercialKBAdapter` and maps its
proprietary identifiers to SNOMED CT through ``kb.crosswalk``.
"""

from __future__ import annotations

from pathlib import Path

from knowledge_base.adapters.base import KBSourceAdapter
from knowledge_base.domain import KBContent


class CommercialKBAdapter(KBSourceAdapter):
    """Placeholder for a licensed commercial drug-knowledge feed."""

    name = "commercial"
    licence_verified = False

    def __init__(self, vendor: str) -> None:
        self.vendor = vendor

    def load(self, source: Path) -> KBContent:
        """Not implemented until a vendor is selected and its feed specification is available."""
        raise NotImplementedError(f"CommercialKBAdapter({self.vendor}): no vendor feed configured.")
