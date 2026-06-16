"""partial index for the "following" timeline

The following feed reads non-deleted rows (posts, reviews, replies, reposts) by a set of
followed users, newest first (keyset on id). A partial (user_id, id) index lets Postgres
index-scan + merge those authors instead of gathering every row and sorting; the partial
predicate just drops tombstones.

Revision ID: 0037
Revises: 0036
Create Date: 2026-06-15
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_reviews_following ON reviews (user_id, id) "
        "WHERE is_deleted = false"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_reviews_following")
