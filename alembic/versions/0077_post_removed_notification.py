"""add POST_REMOVED to the notificationtype enum (author told their post was taken down)

Revision ID: 0077
Revises: 0076
"""
from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE can't run inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'POST_REMOVED'")


def downgrade() -> None:
    # Postgres can't easily drop an enum value; leaving it in place is harmless.
    pass
