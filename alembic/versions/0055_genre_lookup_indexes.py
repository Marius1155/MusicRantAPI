"""Index the genre side of the genre link tables.

The unique constraints all lead with the entity id, so "give me everything in genre X" (the
genre pages) had to scan the whole link table and then join. On prod that made one genre page
about 37s of database time; these make it a lookup.

Revision ID: 0055
Revises: 0054
"""
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_song_genres_ordered_genre_id", "song_genres_ordered", ["genre_id", "song_id"]),
    ("ix_project_genres_ordered_genre_id", "project_genres_ordered", ["genre_id", "project_id"]),
    ("ix_artist_genres_ordered_genre_id", "artist_genres_ordered", ["genre_id", "artist_id"]),
]


def upgrade() -> None:
    # Concurrently: song_genres_ordered is ~1M rows and the importer writes to it constantly.
    with op.get_context().autocommit_block():
        for name, table, cols in _INDEXES:
            op.create_index(name, table, cols, postgresql_concurrently=True, if_not_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table, _ in _INDEXES:
            op.drop_index(name, table_name=table, postgresql_concurrently=True, if_exists=True)
