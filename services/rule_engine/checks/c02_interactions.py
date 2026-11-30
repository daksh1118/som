"""C02 Drug–drug interaction.

Pairwise over all current medicines at ingredient level, against KB interaction records
(symmetric lookup). Each KB record that matches a pair of medicines produces one finding
carrying the KB severity, mechanism, management note, evidence level and source.
Pairs inside one product (an FDC's own ingredients) are skipped unless the policy says otherwise.
"""

from __future__ import annotations

from itertools import combinations

from services.rule_engine.checks.base import CheckContext, ingredient_name, make_finding, med_scope, result
from services.rule_engine.inputs import MedicationEntry
from services.rule_engine.results import CheckCode, CheckResult, Finding

CODE = CheckCode.C02


def _pairs(
    ctx: CheckContext, a: MedicationEntry, a_ings: tuple[str, ...], b: MedicationEntry, b_ings: tuple[str, ...]
) -> list[Finding]:
    out: list[Finding] = []
    lookup = ctx.kb.interactions
    for ia in a_ings:
        for ib in b_ings:
            if ia == ib:
                continue  # same ingredient: duplication (C01), not an interaction
            for ix in lookup(ia, ib):
                meds = [a] if a is b else [a, b]
                text = (
                    f"{ix.severity.value.capitalize()} interaction: {ingredient_name(ctx.kb, ia)} + "
                    f"{ingredient_name(ctx.kb, ib)} ({a.display}" + ("" if a is b else f", {b.display}") + ")"
                )
                out.append(
                    make_finding(
                        CODE,
                        "ddi",
                        ix.severity,
                        text,
                        meds,
                        [ia, ib],
                        rule_ref=f"kb:interaction:{ix.id}",
                        source_ref=ix.source_ref,
                        details={
                            "interaction_id": ix.id,
                            "mechanism": ix.mechanism,
                            "management": ix.management,
                            "evidence_level": ix.evidence_level.value,
                            "intra_product": a is b,
                        },
                    )
                )
    return out


def evaluate(ctx: CheckContext) -> CheckResult:
    """Detect KB-listed interactions between every pair of current medicines."""
    scope = med_scope(ctx)
    findings: list[Finding] = []
    meds = [(m, m.ingredient_ids) for m in scope.meds]  # read once: hot loop below
    for (a, ai), (b, bi) in combinations(meds, 2):
        findings += _pairs(ctx, a, ai, b, bi)
    if ctx.policy.interaction.include_intra_product_pairs:
        for m, mi in meds:
            if len(mi) > 1:
                findings += _pairs(ctx, m, mi, m, mi)  # A–B and B–A collapse to one id in result()
    return result(CODE, findings, scope.reasons)
