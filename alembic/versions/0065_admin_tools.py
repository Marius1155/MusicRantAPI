"""Admin tooling: timed suspensions, comp/purchase provenance, and an admin audit log.

Suspension was a bare boolean, so nothing recorded who did it, why, or when it should lift.
The purchase columns exist so an admin can tell a full-price subscriber from someone on a promo
rate without leaving the app.

Revision ID: 0065
Revises: 0064
"""
import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None

# (column, type) added to users; all nullable, so this is a metadata-only rewrite on PG 11+
_USER_COLUMNS = [
    ("suspended_until", sa.DateTime(timezone=True)),
    ("suspended_at", sa.DateTime(timezone=True)),
    ("suspension_reason", sa.String(500)),
    ("suspended_by_id", sa.Integer()),
    ("closed_by_id", sa.Integer()),
    ("closed_reason", sa.String(500)),
    ("comped_at", sa.DateTime(timezone=True)),
    ("comp_reason", sa.String(500)),
    ("last_purchase_price", sa.Float()),
    ("last_purchase_currency", sa.String(8)),
    ("purchase_offer_code", sa.String(64)),
]

_USER_FKS = [
    ("fk_users_suspended_by", "suspended_by_id"),
    ("fk_users_closed_by", "closed_by_id"),
]


def upgrade() -> None:
    for name, type_ in _USER_COLUMNS:
        op.add_column("users", sa.Column(name, type_, nullable=True))
    for fk_name, column in _USER_FKS:
        op.create_foreign_key(fk_name, "users", "users", [column], ["id"], ondelete="SET NULL")

    op.create_table(
        "admin_actions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("target_type", sa.String(50), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_admin_actions_admin_id", "admin_actions", ["admin_id"])
    op.create_index("ix_admin_actions_created", "admin_actions", ["created_at"])
    op.create_index("ix_admin_actions_target", "admin_actions", ["target_type", "target_id"])

    # The suspension sweep looks for expired timed suspensions; without this it seq-scans users.
    op.create_index(
        "ix_users_suspended_until", "users", ["suspended_until"],
        postgresql_where=sa.text("is_suspended"),
    )
    # Admin user lookup matches on a lowercased prefix; the plain unique btrees can't serve
    # lower(), so without these every admin search is a seq scan of users.
    op.create_index("ix_users_lower_username", "users", [sa.text("lower(username)")])
    op.create_index("ix_users_lower_email", "users", [sa.text("lower(email)")])


def downgrade() -> None:
    op.drop_index("ix_users_lower_email", table_name="users")
    op.drop_index("ix_users_lower_username", table_name="users")
    op.drop_index("ix_users_suspended_until", table_name="users")
    op.drop_index("ix_admin_actions_target", table_name="admin_actions")
    op.drop_index("ix_admin_actions_created", table_name="admin_actions")
    op.drop_index("ix_admin_actions_admin_id", table_name="admin_actions")
    op.drop_table("admin_actions")
    for fk_name, _ in _USER_FKS:
        op.drop_constraint(fk_name, "users", type_="foreignkey")
    for name, _ in _USER_COLUMNS:
        op.drop_column("users", name)
