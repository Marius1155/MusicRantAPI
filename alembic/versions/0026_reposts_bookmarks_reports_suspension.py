"""reposts + bookmarks + report resolution/audit + user suspension

Revision ID: 0026
Revises: 0025
Create Date: 2026-06-14
"""

from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NotificationType += REPOST (must be committed before use)
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'REPOST'")

    # reviews: repost pointer + repost/bookmark counts
    op.add_column("reviews", sa.Column("repost_of_id", sa.Integer(), nullable=True))
    op.add_column("reviews", sa.Column("reposts_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("reviews", sa.Column("bookmarks_count", sa.Integer(), nullable=False, server_default="0"))
    op.create_foreign_key("fk_reviews_repost_of", "reviews", "reviews", ["repost_of_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_reviews_repost_of", "reviews", ["repost_of_id"])

    # reports: status index + resolution audit
    op.create_index("ix_reports_status", "reports", ["status"])
    op.add_column("reports", sa.Column("resolved_by_id", sa.Integer(), nullable=True))
    op.add_column("reports", sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key("fk_reports_resolved_by", "reports", "users", ["resolved_by_id"], ["id"], ondelete="SET NULL")

    # users: suspension flag
    op.add_column("users", sa.Column("is_suspended", sa.Boolean(), nullable=False, server_default=sa.false()))

    # bookmarks
    op.create_table(
        "bookmark_categories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "name", name="uq_bookmark_category"),
    )
    op.create_index("ix_bookmark_categories_user_id", "bookmark_categories", ["user_id"])

    op.create_table(
        "bookmarks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "review_id", name="uq_bookmark"),
    )
    op.create_index("ix_bookmarks_user_id", "bookmarks", ["user_id"])
    op.create_index("ix_bookmarks_review_id", "bookmarks", ["review_id"])

    op.create_table(
        "bookmark_in_categories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("bookmark_id", sa.Integer(), sa.ForeignKey("bookmarks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("bookmark_categories.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("bookmark_id", "category_id", name="uq_bookmark_in_category"),
    )
    op.create_index("ix_bookmark_in_categories_bookmark_id", "bookmark_in_categories", ["bookmark_id"])
    op.create_index("ix_bookmark_in_categories_category_id", "bookmark_in_categories", ["category_id"])


def downgrade() -> None:
    op.drop_table("bookmark_in_categories")
    op.drop_table("bookmarks")
    op.drop_table("bookmark_categories")

    op.drop_column("users", "is_suspended")

    op.drop_constraint("fk_reports_resolved_by", "reports", type_="foreignkey")
    op.drop_column("reports", "resolved_at")
    op.drop_column("reports", "resolved_by_id")
    op.drop_index("ix_reports_status", table_name="reports")

    op.drop_index("ix_reviews_repost_of", table_name="reviews")
    op.drop_constraint("fk_reviews_repost_of", "reviews", type_="foreignkey")
    op.drop_column("reviews", "bookmarks_count")
    op.drop_column("reviews", "reposts_count")
    op.drop_column("reviews", "repost_of_id")
    # the REPOST enum value is left in place (Postgres can't easily drop enum values)
