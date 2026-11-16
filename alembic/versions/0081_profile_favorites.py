"""profile_favorites: a user's ranked favourites per content type, shown on their profile.

One new table, nothing existing touched.

Revision ID: 0081
Revises: 0080
"""
import sqlalchemy as sa
from alembic import op

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "profile_favorites",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "content_type", "object_id", name="uq_profile_favorite"),
    )
    op.create_index(
        "ix_profile_favorites_user_type_position", "profile_favorites",
        ["user_id", "content_type", "position"],
    )


def downgrade() -> None:
    op.drop_index("ix_profile_favorites_user_type_position", table_name="profile_favorites")
    op.drop_table("profile_favorites")
