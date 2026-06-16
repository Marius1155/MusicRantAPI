"""pinned_reviews: posts/reviews a user pins to their profile

Revision ID: 0039
Revises: 0038
Create Date: 2026-06-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pinned_reviews",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("review_id", sa.Integer, sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "review_id", name="uq_pinned_review"),
    )
    op.create_index("ix_pinned_reviews_user_id", "pinned_reviews", ["user_id"])
    op.create_index("ix_pinned_reviews_user_position", "pinned_reviews", ["user_id", "position"])


def downgrade() -> None:
    op.drop_index("ix_pinned_reviews_user_position", table_name="pinned_reviews")
    op.drop_index("ix_pinned_reviews_user_id", table_name="pinned_reviews")
    op.drop_table("pinned_reviews")
