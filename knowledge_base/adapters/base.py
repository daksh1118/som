"""KB source adapter interface.

An adapter turns one external source (DDInter 2, a commercial KB, a criteria set) into a
partial :class:`KBContent`. The release builder merges partial contents from several
adapters into one bundle, which then goes through the normal integrity and checksum
pipeline. Adapters never write to the database and never activate anything.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from knowledge_base.domain import CONTENT_TABLES, KBContent
from services.common.errors import KBIntegrityError


class KBSourceAdapter(ABC):
    """Converts an external source into KB rows."""

    #: Short stable name, recorded as part of the release source description.
    name: str
    #: Licence status. Adapters with ``licence_verified = False`` are refused outside dev.
    licence_verified: bool

    @abstractmethod
    def load(self, source: Path) -> KBContent:
        """Parse ``source`` (a file or directory) into a partial KB content set."""


def merge_contents(parts: list[KBContent]) -> KBContent:
    """Concatenate partial contents table by table.

    Duplicate keys across parts are *not* resolved here. They surface as integrity
    errors in :func:`knowledge_base.bundle.build_bundle`, because silently preferring one
    source over another is a clinical decision.
    """
    if not parts:
        raise KBIntegrityError("No adapter content to merge", [])
    merged = {t: tuple(row for p in parts for row in getattr(p, t)) for t in CONTENT_TABLES}
    return KBContent.model_validate(merged)
