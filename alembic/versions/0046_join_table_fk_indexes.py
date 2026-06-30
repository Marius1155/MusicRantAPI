"""index the second FK on the artist/song join tables

Revision ID: 0046
Revises: 0045
Create Date: 2026-06-30
"""
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_project_songs_song_id", "project_songs", "song_id"),
    ("ix_project_artists_artist_id", "project_artists", "artist_id"),
    ("ix_song_artists_artist_id", "song_artists", "artist_id"),
]


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table, column in _INDEXES:
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} ({column})")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _, _ in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
