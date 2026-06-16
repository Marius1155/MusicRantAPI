"""user subscription status, founder flag, expiry + comp audit

Revision ID: 0023
Revises: 0022
Create Date: 2026-06-13
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

# create_type=False: created explicitly below so add_column doesn't re-emit it
substatus = postgresql.ENUM("none", "trialing", "active", "comped", name="subscriptionstatus", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    substatus.create(bind, checkfirst=True)

    op.add_column("users", sa.Column("subscription_status", substatus, nullable=False, server_default="none"))
    op.add_column("users", sa.Column("is_founder", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("users", sa.Column("subscription_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("comped_by_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_users_comped_by_id_users", "users", "users",
        ["comped_by_id"], ["id"], ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_users_comped_by_id_users", "users", type_="foreignkey")
    op.drop_column("users", "comped_by_id")
    op.drop_column("users", "subscription_expires_at")
    op.drop_column("users", "is_founder")
    op.drop_column("users", "subscription_status")
    substatus.drop(op.get_bind(), checkfirst=True)
