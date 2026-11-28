"""Property-based tests for the KB core (Hypothesis)."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from knowledge_base.bundle import compute_checksum
from knowledge_base.domain import KBBundle, pair_key
from knowledge_base.memory import InMemoryKB
from services.common.hashing import canonical_json
from services.common.logs import scrub_text

ids = st.text(alphabet="abcdefghij._-0123456789", min_size=1, max_size=12)


@given(ids, ids)
def test_pair_key_symmetric_and_sorted(a: str, b: str) -> None:
    assert pair_key(a, b) == pair_key(b, a)
    assert pair_key(a, b)[0] <= pair_key(a, b)[1]


@given(st.decimals(allow_nan=False, allow_infinity=False, places=6, min_value=-10**9, max_value=10**9),
       st.integers(min_value=0, max_value=6))
def test_decimal_canonical_form_ignores_trailing_zeros(value: Decimal, extra_zeros: int) -> None:
    padded = Decimal(f"{value:f}" + ("" if "." in f"{value:f}" else ".") + "0" * extra_zeros)
    assert canonical_json(value) == canonical_json(padded)


@given(st.dictionaries(st.text(max_size=5), st.integers(), max_size=8))
def test_canonical_json_independent_of_insertion_order(d: dict[str, int]) -> None:
    reversed_d = dict(reversed(list(d.items())))
    assert canonical_json(d) == canonical_json(reversed_d)


@settings(max_examples=50, deadline=None)
@given(st.randoms(use_true_random=False))
def test_checksum_invariant_under_row_permutation(bundle: KBBundle, rnd: object) -> None:
    import random  # noqa: PLC0415

    assert isinstance(rnd, random.Random)
    content = bundle.content
    shuffled = {}
    for table in type(content).model_fields:
        rows = list(getattr(content, table))
        rnd.shuffle(rows)
        shuffled[table] = tuple(rows)
    assert compute_checksum(bundle.manifest, content.model_copy(update=shuffled)) == bundle.checksum


@settings(max_examples=100, deadline=None)
@given(st.data())
def test_interaction_lookup_symmetric_over_all_ingredient_pairs(kb: InMemoryKB, data: st.DataObject) -> None:
    ing = sorted(kb.ingredients)
    a = data.draw(st.sampled_from(ing))
    b = data.draw(st.sampled_from(ing))
    assert kb.interactions(a, b) == kb.interactions(b, a)


@given(st.text(max_size=80))
def test_scrub_is_idempotent(text: str) -> None:
    once = scrub_text(text)
    assert scrub_text(once) == once
