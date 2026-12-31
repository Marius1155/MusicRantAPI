"""Date of birth on accounts, and usernames staff reserve for someone.

date_of_birth stays null for accounts from before this; the app asks them on the next start.

Revision ID: 0096
Revises: 0095
"""
import sqlalchemy as sa

from alembic import op

revision = "0096"
down_revision = "0095"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("users", sa.Column("date_of_birth", sa.Date(), nullable=True))
    op.create_table(
        "reserved_usernames",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("username", sa.String(50), nullable=False),
        sa.Column("password_sealed", sa.Text(), nullable=False),
        sa.Column("reserved_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("claimed_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("uq_reserved_usernames_lower", "reserved_usernames",
                    [sa.text("lower(username)")], unique=True)
    op.create_index("ix_reserved_usernames_reserved_by_id", "reserved_usernames", ["reserved_by_id"])
    op.create_index("ix_reserved_usernames_claimed_by_id", "reserved_usernames", ["claimed_by_id"])


def downgrade() -> None:
    op.drop_table("reserved_usernames")
    op.drop_column("users", "date_of_birth")
