"""Dump sync: a LABEL ledger item kind.

Revision ID: 0091
Revises: 0090
"""
from alembic import op

revision = "0091"
down_revision = "0090"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADD VALUE can't run inside the migration's transaction; use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE syncitemkind ADD VALUE IF NOT EXISTS 'LABEL'")


def downgrade() -> None:
    # Postgres can't drop an enum value; LABEL stays in syncitemkind.
    pass
