"""group-chat pictures (12 adaptive colors) + shareable messages

Conversations swap the single `color` for the 12 adaptive colors (matching covers/events);
messages gain a polymorphic shared-entity reference and a SHARE message type.

Revision ID: 0045
Revises: 0044
Create Date: 2026-06-16
"""

import sqlalchemy as sa
from alembic import op

from app.utils.colors import COLOR_FIELDS

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("conversations", "color")
    for field in COLOR_FIELDS:
        op.add_column("conversations",
                      sa.Column(field, sa.String(7), nullable=False, server_default=""))

    op.add_column("messages", sa.Column("shared_content_type", sa.String(50), nullable=True))
    op.add_column("messages", sa.Column("shared_object_id", sa.Integer, nullable=True))

    # ADD VALUE can't run inside the migration's transaction; use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE messagetype ADD VALUE IF NOT EXISTS 'SHARE'")


def downgrade() -> None:
    op.drop_column("messages", "shared_object_id")
    op.drop_column("messages", "shared_content_type")
    for field in COLOR_FIELDS:
        op.drop_column("conversations", field)
    op.add_column("conversations", sa.Column("color", sa.String(7), nullable=False, server_default=""))
    # Postgres can't drop an enum value; SHARE stays in messagetype.
