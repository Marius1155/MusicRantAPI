"""When a user's current paid tier began, for the profile badge's "since" line.

Existing paid users get their comp date, else their join date (the best record there is).

Revision ID: 0089
Revises: 0088
"""
import sqlalchemy as sa
from alembic import op

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("subscription_tier_since", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE users SET subscription_tier_since = COALESCE(comped_at, created_at) "
        "WHERE subscription_tier <> 'FREE'"
    )


def downgrade() -> None:
    op.drop_column("users", "subscription_tier_since")
