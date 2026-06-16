"""add CHOREOGRAPHY to the subreviewtopic enum (music videos + performances)

Revision ID: 0036
Revises: 0035
Create Date: 2026-06-15
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE can't run inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE subreviewtopic ADD VALUE IF NOT EXISTS 'CHOREOGRAPHY'")


def downgrade() -> None:
    # Postgres can't easily drop an enum value; leaving it in place is harmless.
    pass
