"""Mirror popularity_score onto the link rows that lists rank by.

Ranking "top of genre X" or "an artist's biggest songs" meant reading every linked entity off
disk to sort by its score (20s for one page of pop). With the score on the link row, indexed as
(parent, score DESC, id DESC), those lists become a range scan at any page depth.

The backfill only touches rows whose entity actually has a score - the catalog is almost entirely
unrated, so it is a no-op today and stays cheap whenever this runs.

Revision ID: 0056
Revises: 0055
"""
import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

# (link table, entity table, fk column, index name)
_LINKS = [
    ("song_genres_ordered", "songs", "song_id", "ix_song_genres_genre_popularity"),
    ("project_genres_ordered", "projects", "project_id", "ix_project_genres_genre_popularity"),
    ("artist_genres_ordered", "artists", "artist_id", "ix_artist_genres_genre_popularity"),
]
_ARTIST_LINKS = [
    ("song_artists", "songs", "song_id", "ix_song_artists_artist_popularity"),
    ("project_artists", "projects", "project_id", "ix_project_artists_artist_popularity"),
]
# Indexes 0055 added; the new ones lead with the same column and carry the ranking too.
_SUPERSEDED = [
    ("ix_song_genres_ordered_genre_id", "song_genres_ordered"),
    ("ix_project_genres_ordered_genre_id", "project_genres_ordered"),
    ("ix_artist_genres_ordered_genre_id", "artist_genres_ordered"),
]


def upgrade() -> None:
    for table, entity, fk, _ in _LINKS + _ARTIST_LINKS:
        # Constant default: no table rewrite, instant on 32M rows.
        op.add_column(
            table,
            sa.Column("popularity_score", sa.Float(), nullable=False, server_default="0"),
        )
        op.execute(
            f"UPDATE {table} l SET popularity_score = e.popularity_score "
            f"FROM {entity} e WHERE e.id = l.{fk} AND e.popularity_score <> 0"
        )

    with op.get_context().autocommit_block():
        for table, _, fk, index in _LINKS:
            op.create_index(
                index, table, ["genre_id", sa.text("popularity_score DESC"), sa.text(f"{fk} DESC")],
                postgresql_concurrently=True, if_not_exists=True,
            )
        for table, _, fk, index in _ARTIST_LINKS:
            op.create_index(
                index, table, ["artist_id", sa.text("popularity_score DESC"), sa.text(f"{fk} DESC")],
                postgresql_concurrently=True, if_not_exists=True,
            )
        for name, table in _SUPERSEDED:
            op.drop_index(name, table_name=table, postgresql_concurrently=True, if_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table in _SUPERSEDED:
            cols = ["genre_id", table.split("_")[0] + "_id"]
            op.create_index(name, table, cols, postgresql_concurrently=True, if_not_exists=True)
        for _, _, _, index in _LINKS:
            op.drop_index(index, postgresql_concurrently=True, if_exists=True)
        for _, _, _, index in _ARTIST_LINKS:
            op.drop_index(index, postgresql_concurrently=True, if_exists=True)
    for table, _, _, _ in _LINKS + _ARTIST_LINKS:
        op.drop_column(table, "popularity_score")
