"""user auth fields: display_name, social subs, nullable password, CI username

Revision ID: 0008
Revises: 0007
Create Date: 2026-06-07
"""

from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("display_name", sa.String(length=50), nullable=True))
    op.add_column("users", sa.Column("google_sub", sa.String(length=255), nullable=True))
    op.add_column("users", sa.Column("apple_sub", sa.String(length=255), nullable=True))

    # Social-only accounts have no password until the user sets one.
    op.alter_column("users", "hashed_password", existing_type=sa.String(length=255), nullable=True)

    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
    op.create_index("ix_users_apple_sub", "users", ["apple_sub"], unique=True)

    # Case-insensitive uniqueness so "Marius" and "marius" can't both exist.
    op.create_index(
        "uq_users_username_lower", "users", [sa.text("lower(username)")], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_users_username_lower", table_name="users")
    op.drop_index("ix_users_apple_sub", table_name="users")
    op.drop_index("ix_users_google_sub", table_name="users")
    op.alter_column("users", "hashed_password", existing_type=sa.String(length=255), nullable=False)
    op.drop_column("users", "apple_sub")
    op.drop_column("users", "google_sub")
    op.drop_column("users", "display_name")
