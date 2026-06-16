"""review_artists: flatten a review to the artists it concerns (recsys + similarity)

Revision ID: 0019
Revises: 0018
Create Date: 2026-06-12
"""

from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "review_artists",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("review_id", sa.Integer(), nullable=False),
        sa.Column("artist_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["review_id"], ["reviews.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["artist_id"], ["artists.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_review_artists_review_id", "review_artists", ["review_id"])
    op.create_index(
        "ix_review_artists_artist_review", "review_artists", ["artist_id", "review_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_review_artists_artist_review", table_name="review_artists")
    op.drop_index("ix_review_artists_review_id", table_name="review_artists")
    op.drop_table("review_artists")
