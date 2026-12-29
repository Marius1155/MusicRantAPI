import enum
from datetime import date, datetime

from sqlalchemy import (
    Boolean, Column, Date, DateTime, Enum as SQLEnum, Float, ForeignKey, Index, Integer,
    Numeric, String, Table, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import SearchableMixin

# Likes on a Review row (which doubles as post / reply / review).
review_likes = Table(
    "review_likes",
    Base.metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("review_id", Integer, ForeignKey("reviews.id", ondelete="CASCADE"), primary_key=True),
    # the key leads on user_id, so deleting a post needs this to find its likes
    Index("ix_review_likes_review", "review_id"),
)

# Dislikes are no longer used; table kept dormant (no writes) to avoid a data migration.
review_dislikes = Table(
    "review_dislikes",
    Base.metadata,
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("review_id", Integer, ForeignKey("reviews.id", ondelete="CASCADE"), primary_key=True),
    Index("ix_review_dislikes_review", "review_id"),
)


class SubReviewTopic(str, enum.Enum):
    # Shared / multi-type
    LYRICS = "LYRICS"
    PRODUCTION = "PRODUCTION"
    VOCAL_PERFORMANCE = "VOCAL_PERFORMANCE"
    CONCEPT = "CONCEPT"
    REPLAY_VALUE = "REPLAY_VALUE"
    SETLIST = "SETLIST"
    # Project / song
    COHESION = "COHESION"
    ORIGINALITY = "ORIGINALITY"
    HOOK = "HOOK"
    # Cover
    COLOR_PALETTE = "COLOR_PALETTE"
    COMPOSITION = "COMPOSITION"
    TYPOGRAPHY = "TYPOGRAPHY"
    # Music video
    DIRECTION = "DIRECTION"
    VISUALS = "VISUALS"
    EDITING = "EDITING"
    SONG_SYNERGY = "SONG_SYNERGY"
    # Music video + performance
    CHOREOGRAPHY = "CHOREOGRAPHY"
    # Performance
    STAGE_PRESENCE = "STAGE_PRESENCE"
    STAGING = "STAGING"
    # Event
    ATMOSPHERE = "ATMOSPHERE"
    VENUE = "VENUE"


class MediaKind(str, enum.Enum):
    IMAGE = "image"
    VIDEO = "video"
    GIF = "gif"


class NotificationType(str, enum.Enum):
    LIKE = "LIKE"
    REPLY = "REPLY"
    REPOST = "REPOST"
    FOLLOW = "FOLLOW"
    MENTION = "MENTION"
    # System notice to an author: their post was taken down (its video failed NSFW moderation).
    POST_REMOVED = "POST_REMOVED"
    # Staff only (D9): someone passed the daily video-add limit and waits for review
    # (actors = those users), and the app-wide YouTube quota is running low.
    CONTRIBUTOR_REVIEW = "CONTRIBUTOR_REVIEW"
    QUOTA_WARNING = "QUOTA_WARNING"


class ReportStatus(str, enum.Enum):
    PENDING = "PENDING"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class Notification(Base):
    """Coalesced in-app notification: one open (unread) row per (recipient, type, target)
    accumulates actors + count; once read it's closed and the next event starts a fresh row.
    Push throttling lives in Redis, not here."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_recipient_unread", "recipient_id", "is_read"),
        Index("ix_notifications_recipient_created", "recipient_id", "created_at"),
        Index("ix_notifications_recipient_updated", "recipient_id", "updated_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    type: Mapped[NotificationType] = mapped_column(SQLEnum(NotificationType, name="notificationtype"))
    # the liked / replied-to review (post or review); null for targetless types like FOLLOW
    target_review_id: Mapped[int | None] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    recent_actor_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ReviewMention(Base):
    """A user @-mentioned in a post/review/reply. Stored (not parsed at read) so we can
    notify, enforce the mentionee's mention_policy, and render the tag rename-proof: the
    client overlays the link from mentioned_user_id at (offset, length), not the raw text."""

    __tablename__ = "review_mentions"
    __table_args__ = (
        UniqueConstraint("review_id", "mentioned_user_id", name="uq_review_mention"),
        Index("ix_review_mentions_user", "mentioned_user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    mentioned_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # char offset + length of the @handle token in the text, for client rendering
    offset: Mapped[int] = mapped_column(Integer, default=0)
    length: Mapped[int] = mapped_column(Integer, default=0)


class RankedList(Base):
    __tablename__ = "ranked_lists"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RankedItem(Base):
    __tablename__ = "ranked_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ranked_list_id: Mapped[int] = mapped_column(ForeignKey("ranked_lists.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)

    # Polymorphic target - content_type is the table name
    content_type: Mapped[str] = mapped_column(String(50))
    object_id: Mapped[int] = mapped_column(Integer)

    description: Mapped[str] = mapped_column(Text, default="")


class Review(SearchableMixin, Base):
    """One row serves three shapes (Twitter-style):
      - review : content_type + object_id + stars set (parent_id null)
      - post   : all of those null, has text and/or an ordering, maybe media
      - reply  : a post with parent_id set (threaded; root_id points at the thread top)
    """

    __tablename__ = "reviews"
    __table_args__ = (
        Index("ix_reviews_parent", "parent_id"),
        Index("ix_reviews_root", "root_id"),
        # find a user's existing (latest) review of an object for re-review/edit
        Index("ix_reviews_user_object", "user_id", "content_type", "object_id"),
        # "reviews of this object"
        Index("ix_reviews_object", "content_type", "object_id"),
        # reposts of an original / a user's repost of an original (dedupe)
        Index("ix_reviews_repost_of", "repost_of_id"),
        # the "following" timeline: live posts/reviews/replies by author, newest first (keyset on id)
        Index(
            "ix_reviews_following", "user_id", "id",
            postgresql_where=text("is_deleted = false"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    stars: Mapped[float | None] = mapped_column(Numeric(3, 2))
    title: Mapped[str] = mapped_column(String(255), default="")
    text: Mapped[str] = mapped_column(Text, default="")

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    date_created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    date_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Reviewed entity (null for posts/replies)
    content_type: Mapped[str | None] = mapped_column(String(50))
    object_id: Mapped[int | None] = mapped_column(Integer)

    # Threading (Twitter-style): a reply has parent_id; root_id is the conversation top.
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"))
    root_id: Mapped[int | None] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"))

    # A plain repost points at the original; it has no own content, and its likes/replies
    # pool to the original (the reposter just gets a "your repost was liked" notification).
    repost_of_id: Mapped[int | None] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"))

    ranked_list_id: Mapped[int | None] = mapped_column(
        ForeignKey("ranked_lists.id", ondelete="SET NULL"), unique=True
    )

    # True for the user's most recent review of an object (re-reviews flip the old one false).
    is_latest: Mapped[bool] = mapped_column(default=True)
    # Tombstone: deleted but kept (with text/media scrubbed) because it has replies.
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)

    comments_count: Mapped[int] = mapped_column(Integer, default=0)  # direct replies
    likes_count: Mapped[int] = mapped_column(Integer, default=0)
    reposts_count: Mapped[int] = mapped_column(Integer, default=0)
    bookmarks_count: Mapped[int] = mapped_column(Integer, default=0)
    dislikes_count: Mapped[int] = mapped_column(Integer, default=0)  # dormant

    # Reddit-hot score, baked at creation and updated per interaction (weighted: comments
    # count more than reposts, reposts more than likes). Drives feed ranking + the global
    # hot set. See app.services.popularity.review_hot_score.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)


class ReviewMedia(Base):
    """Photos/videos/gif attached to a post or reply (never to a review). At most 4
    (1 gif OR 1 video OR up to 4 images). width/height drive the placeholder aspect ratio."""

    __tablename__ = "review_media"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[MediaKind] = mapped_column(SQLEnum(MediaKind, name="mediakind"))
    url: Mapped[str] = mapped_column(String(500))
    # Storage key prefix for image/video (null for a hot-linked gif); lets a delete remove the asset.
    public_id: Mapped[str | None] = mapped_column(String(255), index=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    # Video only, and set after the transcode: the poster's ceiling rendition depends on the
    # captured frame's orientation, so the client cannot derive it from the video URL.
    # A KLIPY clip has one too: its animated preview.
    poster_url: Mapped[str | None] = mapped_column(String(500))
    # Same as Message.gif_id: set for KLIPY items only.
    gif_id: Mapped[str | None] = mapped_column(String(255))


class ReviewArtist(Base):
    """Flattens a review to the artists of whatever it reviews (resolved once at
    review-creation). Powers "most popular reviews of this artist's music", the
    artist-similarity job, and the artist rating roll-up - without chasing the
    polymorphic content_type/object_id out to the entity types each time."""

    __tablename__ = "review_artists"
    __table_args__ = (
        Index("ix_review_artists_artist_review", "artist_id", "review_id", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"))


class SubReview(Base):
    """A DEAFENING user's per-category sub-rating on a review (stars + optional text)."""

    __tablename__ = "subreviews"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    topic: Mapped[SubReviewTopic] = mapped_column(SQLEnum(SubReviewTopic, name="subreviewtopic"))
    text: Mapped[str] = mapped_column(Text, default="")
    stars: Mapped[float] = mapped_column(Numeric(3, 2))
    position: Mapped[int] = mapped_column(Integer, default=1)


class ObjectCategoryRating(Base):
    """Per-(object, category) aggregate of latest sub-ratings, so a project page can show
    'Lyrics 4.5 / Production 3.5'. Maintained incrementally (sum/count) in the review tx."""

    __tablename__ = "object_category_ratings"
    __table_args__ = (
        UniqueConstraint("content_type", "object_id", "topic", name="uq_objcatrating"),
        Index("ix_objcatrating_object", "content_type", "object_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    content_type: Mapped[str] = mapped_column(String(50))
    object_id: Mapped[int] = mapped_column(Integer)
    topic: Mapped[SubReviewTopic] = mapped_column(SQLEnum(SubReviewTopic, name="subreviewtopic"))
    count: Mapped[int] = mapped_column(Integer, default=0)
    sum_stars: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    star_average: Mapped[float] = mapped_column(Float, default=0.0)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(Text)

    # Polymorphic target - content_type is the table name
    content_type: Mapped[str] = mapped_column(String(50))
    object_id: Mapped[int] = mapped_column(Integer)

    status: Mapped[ReportStatus] = mapped_column(
        SQLEnum(ReportStatus, name="reportstatus"), default=ReportStatus.PENDING, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # admin who resolved/dismissed it (audit)
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookmarkCategory(Base):
    """User-named folder for bookmarks (a bookmark can be in several)."""

    __tablename__ = "bookmark_categories"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_bookmark_category"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Bookmark(Base):
    """A user saving a post/review (drives the public bookmarks_count). Private."""

    __tablename__ = "bookmarks"
    __table_args__ = (UniqueConstraint("user_id", "review_id", name="uq_bookmark"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BookmarkInCategory(Base):
    """Folder membership; a bookmark may belong to multiple categories."""

    __tablename__ = "bookmark_in_categories"
    __table_args__ = (UniqueConstraint("bookmark_id", "category_id", name="uq_bookmark_in_category"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    bookmark_id: Mapped[int] = mapped_column(ForeignKey("bookmarks.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("bookmark_categories.id", ondelete="CASCADE"), index=True)


class MergeStatus(str, enum.Enum):
    PENDING = "pending"    # awaiting an admin decision
    APPROVED = "approved"  # merged; the row is the audit record
    REJECTED = "rejected"  # admin said these are different songs


class MergeSource(str, enum.Enum):
    DETECTED = "detected"  # proposed by scripts/detect_song_merges.py
    USER = "user"          # submitted by a subscriber


class SongMergeRequest(Base):
    """A proposal that two song rows are the same song, pending an admin decision.

    MusicBrainz holds several recordings of one song by one artist ("Vogue" by Madonna is 26
    rows here), which splits ratings across rows since a review points at a single song id.
    Merging is destructive, so nothing merges without an admin approving it; both the
    detector and user submissions land in this one queue.

    After approval the row IS the audit record: `absorbed` keeps what the loser carried
    (musicbrainz_id, isrc, isrcs, project ids) so the merge stays reconstructable, and the
    stored `musicbrainz_id` is what stops re-derivation from recreating the loser.
    """

    __tablename__ = "song_merge_requests"
    __table_args__ = (
        # One open proposal per pair; approved/rejected history is kept alongside it.
        Index(
            "uq_song_merge_pending", "winner_song_id", "loser_song_id",
            unique=True, postgresql_where=text("status = 'PENDING'"),
        ),
        Index("ix_song_merge_status_created", "status", "date_created"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # The survivor keeps its FK (if it is ever deleted the proposal is meaningless).
    winner_song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    # NO foreign key on purpose: approving a merge deletes this row's song, and an FK with
    # ON DELETE CASCADE would take the audit record with it - the merge would erase its own
    # evidence. Kept as a plain id; `absorbed` holds the MBID/title/ISRCs that outlive it.
    loser_song_id: Mapped[int] = mapped_column(Integer, index=True)

    status: Mapped[MergeStatus] = mapped_column(
        SQLEnum(MergeStatus, name="mergestatus"), default=MergeStatus.PENDING, index=True
    )
    source: Mapped[MergeSource] = mapped_column(SQLEnum(MergeSource, name="mergesource"))
    # Null for detector proposals.
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    note: Mapped[str] = mapped_column(Text, default="")

    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the loser carried, kept so an approved merge can be reconstructed.
    absorbed: Mapped[dict | None] = mapped_column(JSONB)

    date_created: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class ContributorReview(Base):
    """A user who passed the daily YouTube-resolve soft limit on one (Pacific) day (D9).
    Pending until staff approve it (the user becomes a trusted contributor) or dismiss it."""

    __tablename__ = "contributor_reviews"
    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_contributor_review_user_day"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # "approved" | "dismissed"; null while pending
    decision: Mapped[str | None] = mapped_column(String(16))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
