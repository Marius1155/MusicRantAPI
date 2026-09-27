"""Per-user DM quick-reaction bar, so the chosen emojis follow the account across devices.

Nullable with no default: null means "the default set", which lives in the API
(schemas.profile.DEFAULT_QUICK_REACTIONS), so changing the defaults needs no data migration.

Revision ID: 0072
Revises: 0071
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_settings", sa.Column("quick_reactions", postgresql.ARRAY(sa.String(16)), nullable=True))


def downgrade() -> None:
    op.drop_column("user_settings", "quick_reactions")
