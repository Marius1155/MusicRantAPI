"""Saved GIFs and user-named GIF lists.

Three new tables, nothing existing touched.

Revision ID: 0075
Revises: 0074
"""
import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_gifs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("giphy_id", sa.String(64), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "giphy_id", name="uq_saved_gifs_user_giphy"),
    )
    op.create_index("ix_saved_gifs_user_created", "saved_gifs", ["user_id", "created_at"])
    op.create_table(
        "gif_lists",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_gif_lists_user", "gif_lists", ["user_id"])
    op.create_table(
        "gif_list_items",
        sa.Column("list_id", sa.Integer(), sa.ForeignKey("gif_lists.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("saved_gif_id", sa.Integer(), sa.ForeignKey("saved_gifs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("gif_list_items")
    op.drop_index("ix_gif_lists_user", table_name="gif_lists")
    op.drop_table("gif_lists")
    op.drop_index("ix_saved_gifs_user_created", table_name="saved_gifs")
    op.drop_table("saved_gifs")
