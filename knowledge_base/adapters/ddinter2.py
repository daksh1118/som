"""DDInter 2 adapter (prototype / research only).

TODO(clinical-review): licence. DDInter content may not be licensed for commercial
clinical use; confirm the terms before any non-research deployment.
TODO: confirm the exact DDInter 2 export format (columns, severity vocabulary) and map its
severity levels to :class:`knowledge_base.domain.Severity` with pharmacist sign-off.
Until both are done, this adapter refuses to run instead of guessing a format.
"""

from __future__ import annotations

from pathlib import Path

from knowledge_base.adapters.base import KBSourceAdapter
from knowledge_base.domain import KBContent


class DDInter2Adapter(KBSourceAdapter):
    """Parses a DDInter 2 export into ingredient + interaction rows."""

    name = "ddinter2"
    licence_verified = False

    def load(self, source: Path) -> KBContent:
        """Not implemented until the export format and severity mapping are confirmed."""
        raise NotImplementedError(
            "DDInter2Adapter: export format and severity mapping need confirmation (see module docstring)."
        )
