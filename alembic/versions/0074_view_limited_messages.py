"""View-once / view-twice DM media.

- messages.view_limit: how many times each recipient may open the photo/video (null = kept).
- message_views: how many times each recipient has opened it.

Both are additive (a nullable column and a new table), so no existing rows are touched.

Revision ID: 0074
Revises: 0073
"""
import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("view_limit", sa.Integer(), nullable=True))
    op.create_table(
        "message_views",
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_viewed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("message_views")
    op.drop_column("messages", "view_limit")
