"""apple lazy-enrichment markers + project barcode + artist gender/tiktok

Revision ID: 0003
Revises: 0002
Create Date: 2026-06-01
"""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Lazy Apple Music enrichment: timestamp of the last lookup (null = never).
    op.add_column("songs", sa.Column("apple_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("projects", sa.Column("apple_checked_at", sa.DateTime(timezone=True), nullable=True))

    # UPC/EAN from the chosen release, kept for lazy Apple album lookups.
    op.add_column("projects", sa.Column("barcode", sa.String(20), nullable=True))

    # Derived from the MusicBrainz mirror.
    op.add_column("artists", sa.Column("gender", sa.String(50), nullable=True))
    op.add_column("artists", sa.Column("tiktok", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("artists", "tiktok")
    op.drop_column("artists", "gender")
    op.drop_column("projects", "barcode")
    op.drop_column("projects", "apple_checked_at")
    op.drop_column("songs", "apple_checked_at")
