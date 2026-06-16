"""mentions: review_mentions table, user_settings.mention_policy, MENTION notif value

Revision ID: 0044
Revises: 0043
Create Date: 2026-06-16
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

mention_policy = postgresql.ENUM("EVERYONE", "FOLLOWING", "NOBODY", name="mentionpolicy")


def upgrade() -> None:
    mention_policy.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "user_settings",
        sa.Column("mention_policy", mention_policy, nullable=False, server_default="EVERYONE"),
    )

    op.create_table(
        "review_mentions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("review_id", sa.Integer, sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mentioned_user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("offset", sa.Integer, nullable=False, server_default="0"),
        sa.Column("length", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("review_id", "mentioned_user_id", name="uq_review_mention"),
    )
    op.create_index("ix_review_mentions_review_id", "review_mentions", ["review_id"])
    op.create_index("ix_review_mentions_user", "review_mentions", ["mentioned_user_id"])

    # ADD VALUE can't run inside the migration's transaction; use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'MENTION'")


def downgrade() -> None:
    op.drop_index("ix_review_mentions_user", table_name="review_mentions")
    op.drop_index("ix_review_mentions_review_id", table_name="review_mentions")
    op.drop_table("review_mentions")
    op.drop_column("user_settings", "mention_policy")
    mention_policy.drop(op.get_bind(), checkfirst=True)
    # Postgres can't drop an enum value; MENTION stays in notificationtype.
