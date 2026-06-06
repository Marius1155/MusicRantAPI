"""song isrcs array (full ISRC set for Apple Music lookups)

Revision ID: 0004
Revises: 0003
Create Date: 2026-06-01
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Full set of a recording's ISRCs; Song.isrc remains the canonical dedup key.
    op.add_column(
        "songs",
        sa.Column("isrcs", postgresql.ARRAY(sa.String(length=12)), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("songs", "isrcs")
