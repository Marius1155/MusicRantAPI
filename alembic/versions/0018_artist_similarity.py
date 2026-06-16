"""artist_similarity: directioned top-K similar-artist scores (source of truth, no cache)

Revision ID: 0018
Revises: 0017
Create Date: 2026-06-12
"""

from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artist_similarity",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("artist_id", sa.Integer(), nullable=False),
        sa.Column("other_artist_id", sa.Integer(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["artist_id"], ["artists.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["other_artist_id"], ["artists.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("artist_id", "other_artist_id", name="uq_artist_similarity_pair"),
    )
    op.create_index(
        "ix_artist_similarity_artist_score", "artist_similarity", ["artist_id", "score"]
    )


def downgrade() -> None:
    op.drop_index("ix_artist_similarity_artist_score", table_name="artist_similarity")
    op.drop_table("artist_similarity")
