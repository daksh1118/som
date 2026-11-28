"""In-memory, read-only index over one KB release.

Built once per activation and then shared read-only by all requests. Every lookup used
on the synchronous path is an O(1) dict access. Keys are:

* ingredient id: ingredient, ATC level 4, allergy classes, drug–disease, renal,
  hepatic and dose-limit rules;
* sorted ingredient pair: interactions (so A–B and B–A hit the same entry);
* product id / case-folded brand name: product and its ingredient composition.

Lookups return immutable tuples. A missing key returns ``()`` / ``None``. The caller has
to tell "no rule exists" apart from "ingredient unknown to the KB" (:meth:`has_ingredient`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from types import MappingProxyType

from knowledge_base.domain import (
    AgeGroup,
    AllergyClass,
    CriteriaRule,
    CriteriaSet,
    Crosswalk,
    DoseLimit,
    DrugDisease,
    HepaticRule,
    Ingredient,
    Interaction,
    KBBundle,
    Product,
    ProductIngredient,
    RenalRule,
    Route,
    pair_key,
)


def _group[K, V](items: Iterable[V], key: Callable[[V], K]) -> MappingProxyType[K, tuple[V, ...]]:
    out: defaultdict[K, list[V]] = defaultdict(list)
    for item in items:
        out[key(item)].append(item)
    return MappingProxyType({k: tuple(v) for k, v in out.items()})


def _atc4(ingredient: Ingredient) -> str:
    level4 = ingredient.atc_level4
    if level4 is None:  # pragma: no cover - filtered by caller
        raise ValueError("ingredient has no ATC level 4")
    return level4


def normalise_brand(text: str) -> str:
    """Case-fold and collapse whitespace for exact brand-dictionary matching."""
    return " ".join(text.casefold().split())


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """Identity of the loaded release, stamped on every check result (reproducibility)."""

    release_id: str
    version: str
    checksum: str
    synthetic: bool
    label: str


@dataclass(frozen=True, slots=True)
class InMemoryKB:
    """Immutable index over a :class:`KBBundle`. Construct with :meth:`from_bundle`."""

    info: ReleaseInfo
    ingredients: MappingProxyType[str, Ingredient]
    ingredients_by_snomed: MappingProxyType[str, Ingredient]
    ingredients_by_atc4: MappingProxyType[str, tuple[Ingredient, ...]]
    products: MappingProxyType[str, Product]
    products_by_snomed: MappingProxyType[str, Product]
    products_by_brand: MappingProxyType[str, tuple[Product, ...]]
    composition: MappingProxyType[str, tuple[ProductIngredient, ...]]
    interactions_by_pair: MappingProxyType[tuple[str, str], tuple[Interaction, ...]]
    allergy_classes_by_ingredient: MappingProxyType[str, tuple[AllergyClass, ...]]
    ingredients_by_allergy_class: MappingProxyType[str, tuple[AllergyClass, ...]]
    drug_disease_by_ingredient: MappingProxyType[str, tuple[DrugDisease, ...]]
    renal_rules_by_ingredient: MappingProxyType[str, tuple[RenalRule, ...]]
    hepatic_rules_by_ingredient: MappingProxyType[str, tuple[HepaticRule, ...]]
    dose_limits: MappingProxyType[tuple[str, Route, AgeGroup], DoseLimit]
    dose_limit_age_groups: MappingProxyType[str, frozenset[AgeGroup]]
    criteria_by_set: MappingProxyType[CriteriaSet, tuple[CriteriaRule, ...]]
    crosswalk_by_snomed: MappingProxyType[str, Crosswalk]
    _stats: MappingProxyType[str, int] = field(default_factory=lambda: MappingProxyType({}))

    @classmethod
    def from_bundle(cls, bundle: KBBundle, release_id: str) -> InMemoryKB:
        """Index a validated bundle. ``release_id`` is the DB id (or ``dir:<checksum>``)."""
        c = bundle.content
        m = bundle.manifest
        ing = {i.id: i for i in c.ingredients}
        return cls(
            info=ReleaseInfo(release_id, m.version, bundle.checksum, m.synthetic, m.label),
            ingredients=MappingProxyType(ing),
            ingredients_by_snomed=MappingProxyType(
                {i.snomed_substance_id: i for i in c.ingredients if i.snomed_substance_id}
            ),
            ingredients_by_atc4=_group(
                (i for i in c.ingredients if i.atc_level4), _atc4
            ),
            products=MappingProxyType({p.id: p for p in c.products}),
            products_by_snomed=MappingProxyType(
                {p.snomed_product_id: p for p in c.products if p.snomed_product_id}
            ),
            products_by_brand=_group(c.products, lambda p: normalise_brand(p.brand_name)),
            composition=_group(c.product_ingredients, lambda pi: pi.product_id),
            interactions_by_pair=_group(c.interactions, lambda x: x.pair),
            allergy_classes_by_ingredient=_group(c.allergy_classes, lambda a: a.ingredient_id),
            ingredients_by_allergy_class=_group(c.allergy_classes, lambda a: a.allergy_class_code),
            drug_disease_by_ingredient=_group(c.drug_disease, lambda d: d.ingredient_id),
            renal_rules_by_ingredient=_group(c.renal_rules, lambda r: r.ingredient_id),
            hepatic_rules_by_ingredient=_group(c.hepatic_rules, lambda r: r.ingredient_id),
            dose_limits=MappingProxyType(
                {(d.ingredient_id, d.route, d.age_group): d for d in c.dose_limits}
            ),
            dose_limit_age_groups=MappingProxyType(
                {k: frozenset(d.age_group for d in v)
                 for k, v in _group(c.dose_limits, lambda d: d.ingredient_id).items()}
            ),
            criteria_by_set=_group(c.criteria_rules, lambda r: r.criteria_set),
            crosswalk_by_snomed=MappingProxyType({x.snomed_id: x for x in c.crosswalk}),
            _stats=MappingProxyType(
                {t: len(getattr(c, t)) for t in type(c).model_fields}
            ),
        )

    # ------------------------------------------------------------------ lookups

    def has_ingredient(self, ingredient_id: str) -> bool:
        """True if the KB knows this ingredient (lets callers distinguish 'unknown' from 'no rule')."""
        return ingredient_id in self.ingredients

    def interactions(self, a: str, b: str) -> tuple[Interaction, ...]:
        """All interaction records for the unordered pair {a, b}."""
        return self.interactions_by_pair.get(pair_key(a, b), ())

    def product_ingredients(self, product_id: str) -> tuple[ProductIngredient, ...]:
        """Ingredient composition of a product (FDCs return several rows)."""
        return self.composition.get(product_id, ())

    def products_for_brand(self, brand_text: str) -> tuple[Product, ...]:
        """Exact (normalised) brand-name dictionary match."""
        return self.products_by_brand.get(normalise_brand(brand_text), ())

    def same_atc4(self, ingredient_id: str) -> tuple[Ingredient, ...]:
        """Ingredients sharing the ATC level-4 class of ``ingredient_id`` (including itself)."""
        ingredient = self.ingredients.get(ingredient_id)
        if ingredient is None or ingredient.atc_level4 is None:
            return ()
        return self.ingredients_by_atc4.get(ingredient.atc_level4, ())

    def dose_limit(self, ingredient_id: str, route: Route, age_group: AgeGroup) -> DoseLimit | None:
        """Most specific dose limit: exact (route, age) → (route, any) → (any, age) → (any, any)."""
        for r, g in ((route, age_group), (route, AgeGroup.ANY), (Route.ANY, age_group), (Route.ANY, AgeGroup.ANY)):
            hit = self.dose_limits.get((ingredient_id, r, g))
            if hit is not None:
                return hit
        return None

    @property
    def stats(self) -> MappingProxyType[str, int]:
        """Row counts per table (exposed on /health/ready and in metrics)."""
        return self._stats
