"""import_state.last_dump_sync_at (incremental dump-sync high-water-mark)

Revision ID: 0013
Revises: 0012
Create Date: 2026-06-10
"""

from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("import_state", sa.Column("last_dump_sync_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("import_state", "last_dump_sync_at")
