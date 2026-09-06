"""Index the mirrored release_date (run after scripts/backfill_link_release_dates.py).

Revision ID: 0059
Revises: 0058
"""
import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_song_artists_artist_release", "song_artists", "song_id"),
    ("ix_project_artists_artist_release", "project_artists", "project_id"),
]


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table, fk in _INDEXES:
            op.create_index(
                name, table, ["artist_id", sa.text("release_date DESC"), sa.text(f"{fk} DESC")],
                postgresql_concurrently=True, if_not_exists=True,
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table, _ in _INDEXES:
            op.drop_index(name, table_name=table, postgresql_concurrently=True, if_exists=True)
