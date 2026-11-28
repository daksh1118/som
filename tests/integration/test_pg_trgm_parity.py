"""In-memory trigram scores must equal PostgreSQL pg_trgm (needs the pg_trgm extension)."""

from __future__ import annotations

import os
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from knowledge_base.domain import KBBundle
from knowledge_base.repository import KBReleaseRepository
from services.common.auth import Principal, Role
from services.normalizer.pg_search import PgTrgmCandidateSearch
from services.normalizer.trigram import TrigramIndex

pytestmark = pytest.mark.skipif(
    os.environ.get("SOM_TEST_SKIP_TRGM") == "1", reason="PostgreSQL build without pg_trgm (local embedded server)"
)

ADMIN = Principal(user_id="admin-1", tenant_id="kb", roles=frozenset({Role.ADMIN}))
QUERIES = ["synthamol", "Synthamol 500", "synprazol 20", "synfarin", "cold", "synmet g1", "qwerty"]


async def test_scores_match_pg_trgm(session: AsyncSession, bundle: KBBundle) -> None:
    rid = await KBReleaseRepository(allow_synthetic=True).import_bundle(session, bundle, ADMIN)
    pg = PgTrgmCandidateSearch(session, rid)
    mem = TrigramIndex((f"p:{p.id}", p.brand_name) for p in bundle.content.products)
    for q in QUERIES:
        ours = mem.search(q, limit=10, min_score=Decimal("0.1"))
        theirs = await pg.search(q, limit=10, min_score=Decimal("0.1"))
        assert [(s.key, s.score) for s in ours] == [(s.key, s.score) for s in theirs], q
