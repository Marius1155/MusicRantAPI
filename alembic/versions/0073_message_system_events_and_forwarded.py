"""Group event lines (SYSTEM messages) and the "Forwarded" flag.

- messagetype gains SYSTEM; the event itself is JSON in messages.system_event.
- messages.forwarded marks a copy sent on from another conversation.

Both columns are metadata-only additions (nullable, or NOT NULL with a constant default,
which Postgres 11+ stores without rewriting the table).

Revision ID: 0073
Revises: 0072
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE messagetype ADD VALUE IF NOT EXISTS 'SYSTEM'")
    op.add_column("messages", sa.Column("forwarded", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("messages", sa.Column("system_event", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "system_event")
    op.drop_column("messages", "forwarded")
    # Postgres can't drop an enum value; SYSTEM stays in messagetype.
