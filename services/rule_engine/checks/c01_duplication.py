"""C01 Therapeutic duplication.

* Same active ingredient in two or more current medicines, including ingredients inside
  fixed-dose combinations (one finding per ingredient, listing every medicine).
* Two or more *different* ingredients of the same ATC level-4 class across two or more
  medicines (one finding per class), unless the class or every ingredient pair is
  allow-listed in the check policy.

Ingredients inside a single product never duplicate each other.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from knowledge_base.domain import pair_key
from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C01


def evaluate(ctx: CheckContext) -> CheckResult:
    """Detect same-ingredient and same-ATC4-class duplication across current medicines."""
    scope = med_scope(ctx)
    pol = ctx.policy.duplication
    by_ingredient: defaultdict[str, list[MedicationEntry]] = defaultdict(list)
    for m in scope.meds:
        for iid in m.ingredient_ids:
            by_ingredient[iid].append(m)

    findings: list[Finding] = []
    for iid, meds in sorted(by_ingredient.items()):
        if len(meds) < 2:
            continue
        name = ingredient_name(ctx.kb, iid)
        findings.append(
            make_finding(
                CODE,
                "duplicate_ingredient",
                pol.same_ingredient_severity,
                f"Duplicate {name} in {len(meds)} medicines: " + ", ".join(m.display for m in meds),
                meds,
                [iid],
                rule_ref=f"policy:duplication.same_ingredient:{iid}",
                source_ref=pol.source_ref,
                details={"ingredient_id": iid},
            )
        )

    allowed_pairs = {pair_key(a, b) for a, b in pol.allowed_ingredient_pairs}
    by_class: defaultdict[str, dict[str, list[MedicationEntry]]] = defaultdict(dict)
    for iid, meds in by_ingredient.items():
        ing = ctx.kb.ingredients.get(iid)
        if ing is not None and ing.atc_level4 is not None:
            by_class[ing.atc_level4][iid] = meds
    for atc4, members in sorted(by_class.items()):
        if len(members) < 2 or atc4 in pol.allowed_atc4_classes:
            continue
        entries = {m.entry_id: m for meds in members.values() for m in meds}
        if len(entries) < 2:
            continue  # all class members live inside one product
        ings = sorted(members)
        if all(pair_key(a, b) in allowed_pairs for a, b in combinations(ings, 2)):
            continue
        names = ", ".join(ingredient_name(ctx.kb, i) for i in ings)
        findings.append(
            make_finding(
                CODE,
                "duplicate_class",
                pol.same_atc4_severity,
                f"Same class ({atc4}) in {len(entries)} medicines: {names}",
                entries.values(),
                ings,
                rule_ref=f"policy:duplication.same_atc4:{atc4}",
                source_ref=pol.source_ref,
                details={"atc_level4": atc4},
            )
        )
    return result(CODE, findings, scope.reasons)
