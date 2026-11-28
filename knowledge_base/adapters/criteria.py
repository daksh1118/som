"""Criteria adapter: Beers 2023, STOPP/START v3, ACB, CredibleMeds, WHO AWaRe, NLEM.

Criteria are encoded *by hand* as YAML data rules with citation ids. They are never
generated. Each file under ``knowledge_base/rules/criteria/<set>.yaml`` is a list of
:class:`CriteriaRule`. Encoding the actual criteria content is Phase 6 and needs
pharmacist authoring and review (TODO(clinical-review)). CredibleMeds data needs its own
licence.
"""

from __future__ import annotations

from pathlib import Path

from knowledge_base.adapters.base import KBSourceAdapter
from knowledge_base.domain import CriteriaRule, KBContent
from knowledge_base.loader import parse_yaml
from services.common.errors import KBIntegrityError


class CriteriaAdapter(KBSourceAdapter):
    """Loads hand-encoded criteria YAML files from a directory."""

    name = "criteria"
    licence_verified = False  # CredibleMeds needs a licence; the others need citation review.

    def load(self, source: Path) -> KBContent:
        """Read every ``*.yaml`` file in ``source`` as a list of criteria rules."""
        if not source.is_dir():
            raise KBIntegrityError("Criteria directory not found", [source.name])
        rules: list[CriteriaRule] = []
        for file in sorted(source.glob("*.yaml")):
            doc = parse_yaml(file.read_text(encoding="utf-8")) or []
            rules.extend(CriteriaRule.model_validate(r) for r in doc)
        return KBContent(ingredients=(), criteria_rules=tuple(rules))
