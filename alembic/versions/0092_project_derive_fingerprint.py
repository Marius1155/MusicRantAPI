"""Dump sync: per-album fingerprint of the mirror rows it was derived from.

Revision ID: 0092
Revises: 0091
"""
from alembic import op

revision = "0092"
down_revision = "0091"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable with no default: a catalog-only change, no table rewrite. IF NOT EXISTS because
    # prod got the column by hand during the 2026-12 dump refresh.
    op.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS derive_fingerprint varchar(32)")


def downgrade() -> None:
    op.drop_column("projects", "derive_fingerprint")
