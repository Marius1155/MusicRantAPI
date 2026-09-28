"""users.profile_design: the DEAFENING profile customization document.

Revision ID: 0078
Revises: 0077
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("profile_design", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "profile_design")
