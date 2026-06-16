"""artist catalog_size (discovery affinity denominator)

Revision ID: 0029
Revises: 0028
Create Date: 2026-06-14
"""

from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "artists",
        sa.Column("catalog_size", sa.Integer(), nullable=False, server_default="0"),
    )
    # Backfill: distinct reviewable entities (projects + songs) credited to each artist.
    # Re-run after a catalog import via scripts/backfill_catalog_size.py.
    op.execute(
        """
        UPDATE artists a SET catalog_size = sub.cnt FROM (
            SELECT artist_id, COUNT(*) AS cnt FROM (
                SELECT artist_id FROM project_artists
                UNION ALL
                SELECT artist_id FROM song_artists
            ) x GROUP BY artist_id
        ) sub WHERE a.id = sub.artist_id
        """
    )


def downgrade() -> None:
    op.drop_column("artists", "catalog_size")
