"""index the remaining FK columns that point at projects/songs

Postgres has to find referencing rows to enforce ON DELETE, so an unindexed FK column
means a full scan of the child table per deleted parent row. unresolved_import_tasks
(~152k rows, ON DELETE SET NULL) was making project deletes ~3 orders of magnitude
slower than they should be; the rest are small today but on the same delete path.

Revision ID: 0047
Revises: 0046
Create Date: 2026-08-17
"""
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_unresolved_import_tasks_partial_project_id", "unresolved_import_tasks", "partial_project_id"),
    ("ix_project_alternatives_alternative_id", "project_alternatives", "alternative_id"),
    ("ix_song_alternatives_alternative_id", "song_alternatives", "alternative_id"),
    ("ix_music_video_songs_song_id", "music_video_songs", "song_id"),
    ("ix_performance_video_songs_song_id", "performance_video_songs", "song_id"),
]


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table, column in _INDEXES:
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} ({column})")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _, _ in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
