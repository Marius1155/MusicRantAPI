"""Session revocation that reaches access tokens (audit D3).

users.sessions_revoked_at: access tokens issued before it are refused (password reset/change,
sign out everywhere, admin close/suspend). users.revoked_sessions: {family: unix time} of
single sign-ins ended within the last access-token lifetime (logout, device removal, refresh
reuse). Both nullable with no default, so adding them is instant.

Revision ID: 0083
Revises: 0082
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("sessions_revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("revoked_sessions", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "revoked_sessions")
    op.drop_column("users", "sessions_revoked_at")
