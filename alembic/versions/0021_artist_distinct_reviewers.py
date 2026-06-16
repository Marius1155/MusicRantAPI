"""artists.distinct_reviewers: per-artist reviewer degree (normalizes co-review similarity)

Revision ID: 0021
Revises: 0020
Create Date: 2026-06-12
"""

from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "artists",
        sa.Column("distinct_reviewers", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("artists", "distinct_reviewers")
