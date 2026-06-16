"""artists: lazy Apple-photo enrichment gates (checked_at + apple_artwork_src)

Revision ID: 0022
Revises: 0021
Create Date: 2026-06-13
"""

from alembic import op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artists", sa.Column("artist_photo_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("artists", sa.Column("apple_artwork_src", sa.String(length=500), nullable=True))


def downgrade() -> None:
    op.drop_column("artists", "apple_artwork_src")
    op.drop_column("artists", "artist_photo_checked_at")
