"""KB criteria sets for C11 (lab_drug) and C12 (pregnancy, lactation).

Revision ID: 0004_criteria_sets
Revises: 0003_prioritisation
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0004_criteria_sets"
down_revision = "0003_prioritisation"
branch_labels = None
depends_on = None

SETS = ("beers2023", "stopp_v3", "start_v3", "acb", "qt", "aware", "pregnancy", "lactation", "lab_drug")


def upgrade() -> None:
    """Widen the criteria_set CHECK constraint (existing rows remain valid)."""
    op.execute("ALTER TABLE kb.criteria_rule DROP CONSTRAINT ck_criteria_rule_criteria_set_enum")
    values = ", ".join(f"'{s}'" for s in SETS)
    op.execute(f"ALTER TABLE kb.criteria_rule ADD CONSTRAINT ck_criteria_rule_criteria_set_enum "
               f"CHECK (criteria_set IN ({values}))")


def downgrade() -> None:
    """Refused once releases use the new sets."""
    raise RuntimeError("0004_criteria_sets cannot be downgraded")
