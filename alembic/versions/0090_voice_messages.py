"""Voice messages: an AUDIO message type and the clip's length.

Revision ID: 0090
Revises: 0089
"""
from alembic import op

revision = "0090"
down_revision = "0089"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # IF NOT EXISTS: the autocommit block below commits this first, so a retry must not fail on it.
    op.execute("ALTER TABLE messages ADD COLUMN IF NOT EXISTS duration_ms integer")
    # ADD VALUE can't run inside the migration's transaction; use an autocommit block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE messagetype ADD VALUE IF NOT EXISTS 'AUDIO'")


def downgrade() -> None:
    op.drop_column("messages", "duration_ms")
    # Postgres can't drop an enum value; AUDIO stays in messagetype.
