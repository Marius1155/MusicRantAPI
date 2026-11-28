"""users.apple_refresh_token: encrypted Sign in with Apple refresh token (audit D11/D10).

Kept so the user's Apple tokens can be revoked when they delete their account, as Apple
requires. Nullable, no default: instant.

Revision ID: 0086
Revises: 0085
"""
import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("apple_refresh_token", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "apple_refresh_token")
