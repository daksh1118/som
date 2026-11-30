"""KB bundle canonicalisation, checksum and integrity validation.

A *bundle* is the full content of one KB release. Its checksum is the SHA-256 of the
canonical JSON of ``{"manifest": ..., "content": ...}``, with every table sorted by the
canonical form of its rows. So the checksum is independent of file order, row order,
YAML formatting and Decimal spelling (``500`` == ``500.0``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from itertools import pairwise
from typing import Any

from pydantic import BaseModel

from knowledge_base.domain import (
    CONTENT_TABLES,
    KBBundle,
    KBContent,
    ReleaseManifest,
)
from services.common.errors import KBIntegrityError
from services.common.hashing import canonical_json, sha256_hex
from services.normalizer import units

SYNTHETIC_SOURCE_PREFIX = "SYNTHETIC"

def is_supported_ucum(unit: str) -> bool:
    """True if ``unit`` is canonical UCUM inside the supported subset (see services.normalizer.units).

    TODO(clinical-review): extend the subset with the units used by the licensed KB once known.
    """
    return units.is_supported(unit)


def _sorted_rows(rows: Iterable[BaseModel]) -> list[dict[str, Any]]:
    dumped = [r.model_dump(mode="python") for r in rows]
    return sorted(dumped, key=canonical_json)


def canonical_payload(manifest: ReleaseManifest, content: KBContent) -> dict[str, Any]:
    """Return the order-independent, hashable representation of a release."""
    return {
        "manifest": manifest.model_dump(mode="python"),
        "content": {t: _sorted_rows(getattr(content, t)) for t in CONTENT_TABLES},
    }


def compute_checksum(manifest: ReleaseManifest, content: KBContent) -> str:
    """SHA-256 hex digest of the canonical payload."""
    return sha256_hex(canonical_json(canonical_payload(manifest, content)))


def _duplicates(values: Iterable[object]) -> list[str]:
    return sorted(str(v) for v, n in Counter(values).items() if n > 1)


def integrity_problems(manifest: ReleaseManifest, content: KBContent) -> list[str]:  # noqa: PLR0912
    """Return every referential/semantic problem in a release (empty list = valid).

    Checks: unique keys, foreign keys, FDC consistency, supported UCUM units,
    non-overlapping renal ranges, and (for synthetic releases) that every source
    reference is marked synthetic.
    """
    p: list[str] = []
    ing_ids = {i.id for i in content.ingredients}
    prod_ids = {x.id for x in content.products}

    for table, keys in (
        ("ingredients", [i.id for i in content.ingredients]),
        ("products", [x.id for x in content.products]),
        ("interactions", [x.id for x in content.interactions]),
        ("criteria_rules", [x.id for x in content.criteria_rules]),
        ("product_ingredients", [(x.product_id, x.ingredient_id) for x in content.product_ingredients]),
        ("allergy_classes", [(x.ingredient_id, x.allergy_class_code) for x in content.allergy_classes]),
        ("hepatic_rules", [(x.ingredient_id, x.child_pugh_class) for x in content.hepatic_rules]),
        ("dose_limits", [(x.ingredient_id, x.route, x.age_group) for x in content.dose_limits]),
        ("drug_disease", [(x.ingredient_id, x.condition_code_system, x.condition_code) for x in content.drug_disease]),
        ("crosswalk", [x.snomed_id for x in content.crosswalk]),
    ):
        p.extend(f"{table}: duplicate key {dup}" for dup in _duplicates(keys))

    snomed_subs = [i.snomed_substance_id for i in content.ingredients if i.snomed_substance_id]
    p.extend(f"ingredients: duplicate snomed_substance_id {dup}" for dup in _duplicates(snomed_subs))

    def ref(table: str, value: str, known: set[str], what: str) -> None:
        if value not in known:
            p.append(f"{table}: unknown {what} {value}")

    per_product: Counter[str] = Counter()
    for pi in content.product_ingredients:
        ref("product_ingredients", pi.product_id, prod_ids, "product_id")
        ref("product_ingredients", pi.ingredient_id, ing_ids, "ingredient_id")
        per_product[pi.product_id] += 1
        if not is_supported_ucum(pi.strength_unit_ucum):
            p.append(f"product_ingredients: unsupported UCUM unit {pi.strength_unit_ucum!r} ({pi.product_id})")
    for prod in content.products:
        n = per_product.get(prod.id, 0)
        if n == 0:
            p.append(f"products: {prod.id} has no ingredients")
        elif prod.is_fdc != (n > 1):
            p.append(f"products: {prod.id} is_fdc={prod.is_fdc} but has {n} ingredient(s)")

    for ix in content.interactions:
        ref("interactions", ix.ingredient_a, ing_ids, "ingredient_a")
        ref("interactions", ix.ingredient_b, ing_ids, "ingredient_b")
    for table, rows in (
        ("allergy_classes", content.allergy_classes),
        ("drug_disease", content.drug_disease),
        ("renal_rules", content.renal_rules),
        ("hepatic_rules", content.hepatic_rules),
        ("dose_limits", content.dose_limits),
    ):
        for row in rows:
            ref(table, row.ingredient_id, ing_ids, "ingredient_id")
    p.extend(
        f"dose_limits: unsupported UCUM unit {dl.unit_ucum!r} ({dl.ingredient_id})"
        for dl in content.dose_limits
        if not is_supported_ucum(dl.unit_ucum)
    )

    p.extend(_renal_overlaps(content))
    p.extend(_criteria_problems(content, ing_ids))

    if manifest.synthetic:
        for table in CONTENT_TABLES:
            for row in getattr(content, table):
                src = getattr(row, "source_ref", None) or getattr(row, "citation", None)
                if src is not None and not str(src).upper().startswith(SYNTHETIC_SOURCE_PREFIX):
                    p.append(f"{table}: synthetic release has non-synthetic source {src!r}")
    return p


def _renal_overlaps(content: KBContent) -> list[str]:
    """Renal ranges for the same (ingredient, metric) must not overlap (deterministic match)."""
    out: list[str] = []
    groups: dict[tuple[str, str], list[tuple[Decimal, Decimal]]] = {}
    inf = Decimal("Infinity")
    for r in content.renal_rules:
        groups.setdefault((r.ingredient_id, r.metric.value), []).append(
            (r.min if r.min is not None else Decimal(0), r.max if r.max is not None else inf)
        )
    for (ing, metric), ranges in groups.items():
        ranges.sort()
        if any(lo2 < hi1 for (_lo1, hi1), (lo2, _hi2) in pairwise(ranges)):
            out.append(f"renal_rules: overlapping {metric} ranges for {ing}")
    return out


def build_bundle(manifest: ReleaseManifest, content: KBContent) -> KBBundle:
    """Validate integrity and return a checksummed :class:`KBBundle`.

    Raises:
        KBIntegrityError: listing every problem found.
    """
    problems = integrity_problems(manifest, content)
    if problems:
        raise KBIntegrityError(f"KB release {manifest.version} failed integrity checks", problems)
    return KBBundle(manifest=manifest, content=content, checksum=compute_checksum(manifest, content))


def verify_bundle(bundle: KBBundle) -> None:
    """Re-compute the checksum and re-run integrity checks on an existing bundle.

    Raises:
        KBIntegrityError: if the content no longer matches the recorded checksum.
    """
    actual = compute_checksum(bundle.manifest, bundle.content)
    if actual != bundle.checksum:
        raise KBIntegrityError(
            "KB release checksum mismatch: content was altered after import",
            [f"expected {bundle.checksum}", f"actual {actual}"],
        )
    problems = integrity_problems(bundle.manifest, bundle.content)
    if problems:
        raise KBIntegrityError("KB release failed integrity checks", problems)


def _criteria_problems(content: KBContent, ing_ids: set[str]) -> list[str]:
    """Each criteria rule's logic must validate for its set and reference known ingredients."""
    from knowledge_base.criteria import parse_logic, referenced_ingredients  # noqa: PLC0415 (cycle-free lazy import)

    out: list[str] = []
    for rule in content.criteria_rules:
        try:
            logic = parse_logic(rule.criteria_set, rule.logic_json)
        except ValueError as exc:  # pydantic ValidationError is a ValueError
            out.append(f"criteria_rules: {rule.id} has invalid logic ({str(exc).splitlines()[0]})")
            continue
        out.extend(f"criteria_rules: {rule.id} references unknown ingredient {i}"
                   for i in referenced_ingredients(logic) if i not in ing_ids)
    return out
