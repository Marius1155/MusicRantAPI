"""Store MusicBrainz release-group secondary types on projects.

project_type only says album/EP/single. A compilation, live album or soundtrack is still an
"album" there, so an artist's discography lumps their greatest-hits packages in with the real
records. MusicBrainz already classifies these; we just never read the join table.

Stored as the raw MB names rather than a boolean so splitting out live albums or soundtracks
later needs no second migration. Backfill for existing rows:
scripts/backfill_secondary_types.py.

Revision ID: 0070
Revises: 0069
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column(
            "secondary_types", ARRAY(sa.String(32)),
            nullable=False, server_default="{}",
        ),
    )
    # The artist discography filters on this only after narrowing to one artist, so a plain
    # residual filter is enough there. This index is for the catalog-wide splits (browse a
    # genre's compilations) where there is no artist to narrow by first.
    #
    # CONCURRENTLY: a plain GIN build over ~3.7M projects holds a write lock for minutes, and
    # the import pipeline writes this table constantly.
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_projects_secondary_types", "projects", ["secondary_types"],
            postgresql_using="gin", postgresql_concurrently=True, if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_projects_secondary_types", table_name="projects",
            postgresql_concurrently=True, if_exists=True,
        )
    op.drop_column("projects", "secondary_types")
