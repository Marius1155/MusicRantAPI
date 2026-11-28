"""YouTube add limits and contributor review (audit D9).

- users.trusted_contributor_at / _by_id: staff approved this user past the daily soft limit.
- contributor_reviews: who passed the soft limit on which day, and what staff decided.
- music_videos / performance_videos .created_at: added without a default (instant), then given
  one for new rows, so existing rows stay null instead of forcing a table rewrite.
- notificationtype: CONTRIBUTOR_REVIEW, QUOTA_WARNING (staff notices).

Revision ID: 0084
Revises: 0083
"""
import sqlalchemy as sa
from alembic import op

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE can't run inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'CONTRIBUTOR_REVIEW'")
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'QUOTA_WARNING'")

    op.add_column("users", sa.Column("trusted_contributor_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column(
        "trusted_contributor_by_id", sa.Integer(),
        sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    ))

    op.create_table(
        "contributor_reviews",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.UniqueConstraint("user_id", "day", name="uq_contributor_review_user_day"),
    )
    op.create_index("ix_contributor_reviews_user_id", "contributor_reviews", ["user_id"])
    op.create_index("ix_contributor_reviews_day", "contributor_reviews", ["day"])

    for table in ("music_videos", "performance_videos"):
        op.add_column(table, sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))
        op.execute(f"ALTER TABLE {table} ALTER COLUMN created_at SET DEFAULT now()")
        op.create_index(f"ix_{table}_added_by", table, ["added_by_id"])


def downgrade() -> None:
    for table in ("music_videos", "performance_videos"):
        op.drop_index(f"ix_{table}_added_by", table_name=table)
        op.drop_column(table, "created_at")
    op.drop_table("contributor_reviews")
    op.drop_column("users", "trusted_contributor_by_id")
    op.drop_column("users", "trusted_contributor_at")
    # enum values stay; Postgres can't drop them easily and they are harmless
