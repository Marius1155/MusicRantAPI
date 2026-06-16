"""user follower/following counts

The User model has carried followers_count / following_count, but no migration ever
added them (the columns were introduced on the model without one). The follow endpoints
and the feed's celebrity check both read them, so add them to match the model.

Revision ID: 0030
Revises: 0029
Create Date: 2026-06-14
"""

from alembic import op
import sqlalchemy as sa

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("followers_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("following_count", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("users", "following_count")
    op.drop_column("users", "followers_count")
