"""Administration-route normalisation: SNOMED CT route concepts / text → internal :class:`Route`.

TODO(clinical-review / terminology-review): verify each SNOMED CT concept id against the
NRCeS release in use; extend with India Drug Extension route concepts.
"""

from __future__ import annotations

from typing import Final

from knowledge_base.domain import Route

SNOMED_ROUTES: Final[dict[str, Route]] = {
    "26643006": Route.ORAL,
    "47625008": Route.INTRAVENOUS,
    "78421000": Route.INTRAMUSCULAR,
    "34206005": Route.SUBCUTANEOUS,
    "6064005": Route.TOPICAL,
    "37161004": Route.RECTAL,
    "37839007": Route.SUBLINGUAL,
    "45890007": Route.TRANSDERMAL,
    "54485002": Route.OPHTHALMIC,
    "10547007": Route.OTIC,
    "46713006": Route.NASAL,
    "16857009": Route.VAGINAL,
}

TEXT_ROUTES: Final[dict[str, Route]] = {
    "oral": Route.ORAL,
    "po": Route.ORAL,
    "by mouth": Route.ORAL,
    "orally": Route.ORAL,
    "iv": Route.INTRAVENOUS,
    "intravenous": Route.INTRAVENOUS,
    "im": Route.INTRAMUSCULAR,
    "intramuscular": Route.INTRAMUSCULAR,
    "sc": Route.SUBCUTANEOUS,
    "sq": Route.SUBCUTANEOUS,
    "subcutaneous": Route.SUBCUTANEOUS,
    "topical": Route.TOPICAL,
    "local": Route.TOPICAL,
    "pr": Route.RECTAL,
    "rectal": Route.RECTAL,
    "sl": Route.SUBLINGUAL,
    "sublingual": Route.SUBLINGUAL,
    "transdermal": Route.TRANSDERMAL,
    "inhalation": Route.INHALATION,
    "inhaled": Route.INHALATION,
    "ophthalmic": Route.OPHTHALMIC,
    "eye": Route.OPHTHALMIC,
    "otic": Route.OTIC,
    "ear": Route.OTIC,
    "nasal": Route.NASAL,
    "intranasal": Route.NASAL,
    "vaginal": Route.VAGINAL,
    "pv": Route.VAGINAL,
}


def route_from(snomed_code: str | None, text: str | None) -> str | None:
    """Internal route value, or the original text (which C07 reports as unrecognised), or None."""
    if snomed_code and snomed_code in SNOMED_ROUTES:
        return SNOMED_ROUTES[snomed_code].value
    if text:
        hit = TEXT_ROUTES.get(" ".join(text.casefold().split()))
        return hit.value if hit else text
    return None
