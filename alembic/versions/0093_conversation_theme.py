"""Chat themes: a shared background image and colors per conversation.

Revision ID: 0093
Revises: 0092
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fail the deploy rather than queue messaging queries behind a long transaction.
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Nullable, no default: no table rewrite.
    op.add_column("conversations", sa.Column("theme_background", sa.String(500), nullable=True))
    op.add_column("conversations", sa.Column("theme_colors", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("conversations", "theme_colors")
    op.drop_column("conversations", "theme_background")
