"""Index the reverse direction of the follow graph.

user_follows is keyed (follower_id, followed_id), which answers "who does X follow" but leaves
"who follows X" - the followers list, and the follows-you check on every profile - with nothing to
use. Free to add now, and it stops being free once the graph grows.

Revision ID: 0058
Revises: 0057
"""
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_user_follows_followed", "user_follows", ["followed_id", "follower_id"])


def downgrade() -> None:
    op.drop_index("ix_user_follows_followed", table_name="user_follows")
