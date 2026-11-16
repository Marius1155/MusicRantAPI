"""conversation_participants.cleared_up_to_message_id: delete-for-you.

Revision ID: 0080
Revises: 0079
"""
import sqlalchemy as sa
from alembic import op

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation_participants", sa.Column("cleared_up_to_message_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversation_participants", "cleared_up_to_message_id")
