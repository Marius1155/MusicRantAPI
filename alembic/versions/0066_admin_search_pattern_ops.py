"""Rebuild the admin user-lookup indexes with text_pattern_ops.

0065 created plain btrees on lower(username)/lower(email). This database collates as
en_US.UTF-8, and under any non-C collation a plain btree cannot serve a LIKE 'x%' predicate --
verified with enable_seqscan=off, where the planner still refused them. text_pattern_ops indexes
compare byte-wise, which is exactly what a prefix match needs, and they still serve equality.

Revision ID: 0066
Revises: 0065
"""
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_users_lower_username", "lower(username)"),
    ("ix_users_lower_email", "lower(email)"),
]


def upgrade() -> None:
    for name, expr in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
        op.execute(f"CREATE INDEX {name} ON users (({expr}) text_pattern_ops)")


def downgrade() -> None:
    for name, expr in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
        op.execute(f"CREATE INDEX {name} ON users (({expr}))")
