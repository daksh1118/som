"""Trigram similarity compatible with PostgreSQL ``pg_trgm``.

The in-memory index gives the same scores as ``similarity()`` in pg_trgm (default
settings): lower-case the text, treat each run of alphanumerics as a word, pad each word
with two leading spaces and one trailing space, take the set of 3-grams, and compute
Jaccard similarity of the two sets. Using the same metric means switching between the
in-memory index and :class:`~services.normalizer.pg_search.PgTrgmCandidateSearch` doesn't
change normaliser decisions.

The index is inverted (trigram → product ids), so a query only scores products that share
at least one trigram. That keeps lookups sub-millisecond for tens of thousands of brands.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal

_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def trigrams(text: str) -> frozenset[str]:
    """pg_trgm-style trigram set of ``text``."""
    grams: set[str] = set()
    for word in _WORD.findall(text.lower()):
        padded = f"  {word} "
        grams.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return frozenset(grams)


def similarity(a: str | frozenset[str], b: str | frozenset[str]) -> Decimal:
    """Jaccard similarity of trigram sets, rounded to 4 dp (exact, platform independent)."""
    ta = trigrams(a) if isinstance(a, str) else a
    tb = trigrams(b) if isinstance(b, str) else b
    if not ta or not tb:
        return Decimal(0)
    return (Decimal(len(ta & tb)) / Decimal(len(ta | tb))).quantize(Decimal("0.0001"), ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class ScoredKey:
    """A matched key (e.g. product id) with its similarity score."""

    key: str
    score: Decimal


class TrigramIndex:
    """Inverted trigram index over (key, text) pairs."""

    def __init__(self, entries: Iterable[tuple[str, str]]) -> None:
        self._grams: dict[str, frozenset[str]] = {}
        self._postings: defaultdict[str, set[str]] = defaultdict(set)
        for key, text in entries:
            grams = trigrams(text)
            self._grams[key] = grams
            for g in grams:
                self._postings[g].add(key)

    def search(self, query: str, *, limit: int, min_score: Decimal) -> list[ScoredKey]:
        """Top ``limit`` keys with score ≥ ``min_score``, best first (ties broken by key)."""
        q = trigrams(query)
        if not q:
            return []
        candidates: set[str] = set()
        for g in q:
            candidates |= self._postings.get(g, set())
        scored = [ScoredKey(k, similarity(q, self._grams[k])) for k in candidates]
        scored = [s for s in scored if s.score >= min_score]
        scored.sort(key=lambda s: (-s.score, s.key))
        return scored[:limit]
