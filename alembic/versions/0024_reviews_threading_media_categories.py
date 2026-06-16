"""unified reviews: threading + media + per-category aggregates; drop comments

Revision ID: 0024
Revises: 0023
Create Date: 2026-06-14
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

mediakind = postgresql.ENUM("image", "video", "gif", name="mediakind", create_type=False)

# Full set of sub-review category topics. The subreviewtopic enum type never existed
# (0001 made sub_reviews.topic a plain String), so we create it here. Keep in sync with
# app.models.social.SubReviewTopic; categories are assigned to types in
# app.services.ratings.TOPICS_BY_TYPE.
SUBREVIEW_TOPICS = [
    "LYRICS", "PRODUCTION", "VOCAL_PERFORMANCE", "CONCEPT", "REPLAY_VALUE",
    "SETLIST", "COHESION", "ORIGINALITY", "HOOK", "COLOR_PALETTE",
    "COMPOSITION", "TYPOGRAPHY", "DIRECTION", "VISUALS", "EDITING",
    "SONG_SYNERGY", "STAGE_PRESENCE", "STAGING", "ATMOSPHERE", "VENUE",
]

subreviewtopic = postgresql.ENUM(*SUBREVIEW_TOPICS, name="subreviewtopic", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()

    # Create the subreviewtopic enum (never existed) and rebuild the sub-reviews table to
    # match the model: rename sub_reviews -> subreviews, enum topic, Numeric stars, position.
    subreviewtopic.create(bind, checkfirst=True)
    op.drop_table("sub_reviews")
    op.create_table(
        "subreviews",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic", subreviewtopic, nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("stars", sa.Numeric(3, 2), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index("ix_subreviews_review_id", "subreviews", ["review_id"])

    # reviews: threading + tombstone
    op.add_column("reviews", sa.Column("parent_id", sa.Integer(), nullable=True))
    op.add_column("reviews", sa.Column("root_id", sa.Integer(), nullable=True))
    op.add_column("reviews", sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_foreign_key("fk_reviews_parent", "reviews", "reviews", ["parent_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("fk_reviews_root", "reviews", "reviews", ["root_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_reviews_parent", "reviews", ["parent_id"])
    op.create_index("ix_reviews_root", "reviews", ["root_id"])
    op.create_index("ix_reviews_user_object", "reviews", ["user_id", "content_type", "object_id"])
    op.create_index("ix_reviews_object", "reviews", ["content_type", "object_id"])

    # review_media
    mediakind.create(bind, checkfirst=True)
    op.create_table(
        "review_media",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("kind", mediakind, nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("public_id", sa.String(length=255), nullable=True),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_review_media_review_id", "review_media", ["review_id"])
    op.create_index("ix_review_media_public_id", "review_media", ["public_id"])

    # object_category_ratings
    op.create_table(
        "object_category_ratings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("content_type", sa.String(length=50), nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("topic", postgresql.ENUM(name="subreviewtopic", create_type=False), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sum_stars", sa.Numeric(10, 2), nullable=False, server_default="0"),
        sa.Column("star_average", sa.Float(), nullable=False, server_default="0"),
        sa.UniqueConstraint("content_type", "object_id", "topic", name="uq_objcatrating"),
    )
    op.create_index("ix_objcatrating_object", "object_category_ratings", ["content_type", "object_id"])

    # Drop the old Comment model (replies now live on reviews).
    op.drop_table("comment_likes")
    op.drop_table("comment_dislikes")
    op.drop_table("comments")


def downgrade() -> None:
    # Recreate comments (structure only; enum values added above are left in place).
    op.create_table(
        "comments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("replying_to_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="CASCADE"), nullable=True),
        sa.Column("number_of_replies", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("date_created", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("date_updated", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("likes_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dislikes_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "comment_likes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("comment_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_table(
        "comment_dislikes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("comment_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="CASCADE"), primary_key=True),
    )

    op.drop_index("ix_objcatrating_object", table_name="object_category_ratings")
    op.drop_table("object_category_ratings")
    op.drop_index("ix_review_media_public_id", table_name="review_media")
    op.drop_index("ix_review_media_review_id", table_name="review_media")
    op.drop_table("review_media")
    mediakind.drop(op.get_bind(), checkfirst=True)

    op.drop_index("ix_reviews_object", table_name="reviews")
    op.drop_index("ix_reviews_user_object", table_name="reviews")
    op.drop_index("ix_reviews_root", table_name="reviews")
    op.drop_index("ix_reviews_parent", table_name="reviews")
    op.drop_constraint("fk_reviews_root", "reviews", type_="foreignkey")
    op.drop_constraint("fk_reviews_parent", "reviews", type_="foreignkey")
    op.drop_column("reviews", "is_deleted")
    op.drop_column("reviews", "root_id")
    op.drop_column("reviews", "parent_id")

    # Restore sub_reviews (0001 shape) and drop the enum.
    op.drop_index("ix_subreviews_review_id", table_name="subreviews")
    op.drop_table("subreviews")
    op.create_table(
        "sub_reviews",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic", sa.String(50), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("stars", sa.Float(), nullable=False),
    )
    subreviewtopic.drop(op.get_bind(), checkfirst=True)
