import enum
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Enum as SQLEnum, ForeignKey, Integer, String, Table, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import SearchableMixin

user_follows = Table(
    "user_follows",
    Base.metadata,
    Column("follower_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("followed_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
)


class SubscriptionTier(str, enum.Enum):
    FREE = "free"
    BASIC = "basic"
    PRO = "pro"


class SearchCategory(str, enum.Enum):
    MUSIC = "MUSIC"
    OUTFIT = "OUTFIT"


class User(SearchableMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    subscription_tier: Mapped[SubscriptionTier] = mapped_column(
        SQLEnum(SubscriptionTier, name="subscriptiontier"), default=SubscriptionTier.FREE
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Profile fields (no separate Profile table needed - we own this table)
    banner_picture: Mapped[str | None] = mapped_column(String(500))
    profile_picture: Mapped[str | None] = mapped_column(String(500))
    bio: Mapped[str] = mapped_column(Text, default="")
    pronouns: Mapped[str] = mapped_column(String(100), default="")
    followers_count: Mapped[int] = mapped_column(Integer, default=0)
    following_count: Mapped[int] = mapped_column(Integer, default=0)

    # Color customization
    custom_primary_color: Mapped[str] = mapped_column(String(7), default="")
    custom_secondary_color: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_primary_color: Mapped[str] = mapped_column(String(7), default="")
    profile_picture_secondary_color: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_primary_color: Mapped[str] = mapped_column(String(7), default="")
    banner_picture_secondary_color: Mapped[str] = mapped_column(String(7), default="")

    # Denormalized total review counts
    reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    # Per-type review counts
    project_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    project_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    song_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    song_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    music_video_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    music_video_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    performance_video_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    performance_video_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    cover_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    cover_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)

    event_reviews_count: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_0_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_1: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_1_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_2: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_2_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_3: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_3_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_4: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_4_5: Mapped[int] = mapped_column(Integer, default=0)
    event_reviews_count_5: Mapped[int] = mapped_column(Integer, default=0)


class SearchHistory(Base):
    __tablename__ = "search_history"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    query: Mapped[str] = mapped_column(String(255))
    category: Mapped[SearchCategory] = mapped_column(
        SQLEnum(SearchCategory, name="searchcategory"), index=True
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
