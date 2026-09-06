"""Index the release_date mirror on project_artists.

Split from song_artists: that table's backfill is much longer, and building an index while 32M
rows are still being written just churns it. This one runs once project_artists is filled, which
is what the artist page's album and single rails read.

Revision ID: 0059
Revises: 0058
"""
import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_project_artists_artist_release", "project_artists",
            ["artist_id", sa.text("release_date DESC"), sa.text("project_id DESC")],
            postgresql_concurrently=True, if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_project_artists_artist_release", table_name="project_artists",
                      postgresql_concurrently=True, if_exists=True)
