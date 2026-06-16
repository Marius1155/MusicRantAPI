"""partial indexes on songs/projects added_by_id

Without these, deleting a user (account deletion / GDPR purge) seq-scans the whole catalog
to apply the ON DELETE SET NULL on added_by_id. The column is almost entirely NULL (only
user-added rows set it), so a partial index is tiny and serves the FK lookup.

Revision ID: 0034
Revises: 0033
Create Date: 2026-06-14
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_songs_added_by_id ON songs (added_by_id) "
        "WHERE added_by_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_projects_added_by_id ON projects (added_by_id) "
        "WHERE added_by_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_projects_added_by_id")
    op.execute("DROP INDEX IF EXISTS ix_songs_added_by_id")
