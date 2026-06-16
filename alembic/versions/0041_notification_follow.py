"""follow notifications: nullable target + FOLLOW enum value

A FOLLOW notification has no target review, so target_review_id becomes nullable and the
notificationtype enum gains FOLLOW.

Revision ID: 0041
Revises: 0040
Create Date: 2026-06-15
"""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("notifications", "target_review_id", nullable=True)
    # ADD VALUE can't run inside the migration's transaction; use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'FOLLOW'")


def downgrade() -> None:
    # Postgres can't drop an enum value; leave FOLLOW in place. Just restore NOT NULL
    # (assumes no FOLLOW rows exist, which would have a null target).
    op.execute("DELETE FROM notifications WHERE target_review_id IS NULL")
    op.alter_column("notifications", "target_review_id", nullable=False)
