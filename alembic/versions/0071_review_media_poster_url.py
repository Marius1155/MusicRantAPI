"""Store the poster URL for a posted video.

The poster is captured by MediaConvert after the post already exists, and its largest
rendition depends on the frame's orientation (a portrait clip tops out at 512, a landscape one
at 1024). The client cannot derive that from the video URL, so the finished poster is stored
when the transcode completes.

Revision ID: 0071
Revises: 0070
"""
import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("review_media", sa.Column("poster_url", sa.String(500), nullable=True))
    op.add_column("messages", sa.Column("poster_url", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "poster_url")
    op.drop_column("review_media", "poster_url")
