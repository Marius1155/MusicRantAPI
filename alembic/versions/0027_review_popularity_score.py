"""review popularity score (Reddit-hot, for the feed)

Revision ID: 0027
Revises: 0026
Create Date: 2026-06-14
"""

from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # popularity_score exists from 0001 as Integer; the feed needs a Float + index.
    op.alter_column(
        "reviews", "popularity_score",
        type_=sa.Float(), existing_type=sa.Integer(),
        nullable=False, server_default="0",
    )
    op.create_index("ix_reviews_popularity_score", "reviews", ["popularity_score"])
    # Seed existing rows with the Reddit-hot score (weights match the defaults:
    # like=1, repost=3, comment=4). Postgres log() is base-10.
    op.execute(
        """
        UPDATE reviews SET popularity_score =
            log(greatest(likes_count + 3 * reposts_count + 4 * comments_count, 1))
            + (extract(epoch from date_created) - 1134028003) / 45000.0
        """
    )


def downgrade() -> None:
    op.drop_index("ix_reviews_popularity_score", table_name="reviews")
    op.alter_column(
        "reviews", "popularity_score",
        type_=sa.Integer(), existing_type=sa.Float(),
        nullable=False, server_default=None,
    )
