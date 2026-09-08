"""Index the release_date mirror on song_artists.

Run after scripts/backfill_link_release_dates.py --table song_artists has finished; the column is
useless until it is filled, and indexing 32M rows mid-backfill only bloats the index.

Sequenced after 0062 so this lands once the pending dump-sync derive is done: that run
rewrites song_artists heavily, and maintaining a 1.2GB index across it costs far more than
building it once at the end.

Revision ID: 0061
Revises: 0062
"""
import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_song_artists_artist_release", "song_artists",
            ["artist_id", sa.text("release_date DESC"), sa.text("song_id DESC")],
            postgresql_concurrently=True, if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_song_artists_artist_release", table_name="song_artists",
                      postgresql_concurrently=True, if_exists=True)
