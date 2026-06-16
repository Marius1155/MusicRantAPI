"""user_settings: per-user preferences (notifications, marketing email)

Revision ID: 0040
Revises: 0039
Create Date: 2026-06-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

_BOOL_TRUE = sa.text("true")


def upgrade() -> None:
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("push_enabled", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_likes", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_replies", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_reposts", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_follows", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_mentions", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("notif_messages", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("email_marketing", sa.Boolean, nullable=False, server_default=_BOOL_TRUE),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("user_settings")
