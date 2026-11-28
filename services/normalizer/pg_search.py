"""PostgreSQL ``pg_trgm`` candidate search over ``kb.product`` (ADR-0005).

The synchronous normaliser uses the in-memory :class:`~services.normalizer.trigram.TrigramIndex`
(no network hop on the hot path). This adapter serves admin and terminology tooling and an
OpenSearch switch-over, and the integration suite uses it to show that in-memory scores
equal ``pg_trgm.similarity()``.
"""

from __future__ import annotations

import uuid
from decimal import ROUND_HALF_EVEN, Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from services.normalizer.trigram import ScoredKey

_SQL = text(
    """
    SELECT id, similarity(lower(brand_name), lower(:q)) AS score
    FROM kb.product
    WHERE release_id = :rid AND similarity(lower(brand_name), lower(:q)) >= :min_score
    ORDER BY score DESC, id
    LIMIT :limit
    """
)


class PgTrgmCandidateSearch:
    """Brand fuzzy search with PostgreSQL pg_trgm (requires the extension)."""

    def __init__(self, session: AsyncSession, release_id: uuid.UUID) -> None:
        self._session = session
        self._release_id = release_id

    async def search(self, query: str, *, limit: int, min_score: Decimal) -> list[ScoredKey]:
        """Top ``limit`` products (keys ``p:<id>``, matching the in-memory index) by similarity."""
        rows = await self._session.execute(
            _SQL, {"q": query, "rid": self._release_id, "min_score": float(min_score), "limit": limit}
        )
        return [
            ScoredKey(f"p:{r.id}", Decimal(str(r.score)).quantize(Decimal("0.0001"), ROUND_HALF_EVEN))
            for r in rows
        ]
