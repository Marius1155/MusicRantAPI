"""user roles + cover moderation status (user-uploaded alternative covers)

Revision ID: 0014
Revises: 0013
Create Date: 2026-06-10
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

# create_type=False: we create the types explicitly below, so add_column must not re-emit it
userrole = postgresql.ENUM("user", "admin", "superuser", name="userrole", create_type=False)
coverstatus = postgresql.ENUM("pending", "approved", "disapproved", name="coverstatus", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    userrole.create(bind, checkfirst=True)
    coverstatus.create(bind, checkfirst=True)

    op.add_column("users", sa.Column("role", userrole, nullable=False, server_default="user"))
    op.create_index("ix_users_role", "users", ["role"])

    # Existing covers are all MusicBrainz imports -> approved; new uploads default pending.
    op.add_column("covers", sa.Column("status", coverstatus, nullable=False, server_default="approved"))
    op.alter_column("covers", "status", server_default="pending")
    op.create_index("ix_covers_status", "covers", ["status"])
    op.add_column("covers", sa.Column("public_id", sa.String(length=255), nullable=True))
    op.drop_column("covers", "is_confirmed")


def downgrade() -> None:
    op.add_column("covers", sa.Column("is_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.drop_column("covers", "public_id")
    op.drop_index("ix_covers_status", table_name="covers")
    op.drop_column("covers", "status")
    op.drop_index("ix_users_role", table_name="users")
    op.drop_column("users", "role")
    coverstatus.drop(op.get_bind(), checkfirst=True)
    userrole.drop(op.get_bind(), checkfirst=True)
