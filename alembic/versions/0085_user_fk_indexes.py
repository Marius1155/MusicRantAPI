"""Indexes for every foreign key to users that had none (audit D10).

Deleting an account now deletes the users row at once, and Postgres then checks every
column that references it. Without an index each check is a full scan: on the bench copy
(1M users) the four self-references on users took ~1.4s each and user_affinity.user_b 0.3s.
Partial (only non-null rows, which is almost none of them), so they are tiny, and
CONCURRENTLY so building them never blocks writes.

Revision ID: 0085
Revises: 0084
"""
from alembic import op

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("users", "closed_by_id"),
    ("users", "comped_by_id"),
    ("users", "suspended_by_id"),
    ("users", "trusted_contributor_by_id"),
    ("user_affinity", "user_b"),
    ("message_reactions", "user_id"),
    ("message_views", "user_id"),
    ("contributor_reviews", "decided_by_id"),
    ("conversations", "created_by_id"),
    ("covers", "added_by_id"),
    ("events", "added_by_id"),
    ("event_series", "added_by_id"),
    ("reports", "resolved_by_id"),
    ("song_merge_requests", "reviewed_by_id"),
    ("unresolved_import_tasks", "importer_id"),
)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for table, column in _COLUMNS:
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{table}_{column}_fk "
                f"ON {table} ({column}) WHERE {column} IS NOT NULL"
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for table, column in _COLUMNS:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS ix_{table}_{column}_fk")
