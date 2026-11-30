"""Shard the audit hash chain per tenant and index the chain-head lookup.

Revision ID: 0005_audit_chain_shards
Revises: 0004_criteria_sets
Create Date: 2026-11-30

Phase 8 load test: appends were serialised on one advisory lock per tenant, and the chain-head
lookup (``ORDER BY seq DESC LIMIT 1`` per tenant) had no supporting index, so one hospital's
checks queued behind each other (statement timeouts at ~50 checks/s on the test machine).

* ``shard``: which of the tenant's independent linear chains an entry belongs to. Existing
  rows are shard 0 and still verify (the hash formula is unchanged).
* ``ix_audit_chain_tenant_shard_seq``: chain-head lookup per (tenant, shard).
"""

from __future__ import annotations

from alembic import op

revision = "0005_audit_chain_shards"
down_revision = "0004_criteria_sets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the shard column (constant default: no table rewrite) and the lookup index."""
    op.execute("ALTER TABLE app.audit_chain ADD COLUMN shard SMALLINT NOT NULL DEFAULT 0")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_chain_tenant_shard_seq ON app.audit_chain (tenant_id, shard, seq DESC)"
    )


def downgrade() -> None:
    """Refused once more than one shard is in use (merging chains would break their linkage)."""
    raise RuntimeError("0005_audit_chain_shards cannot be downgraded")
