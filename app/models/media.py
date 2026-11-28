import enum
from datetime import datetime

from sqlalchemy import Column, DateTime, Enum as SQLEnum, Float, ForeignKey, Integer, String, Table, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import AdaptiveColorsMixin, SearchableMixin


class CoverStatus(str, enum.Enum):
    PENDING = "pending"          # user-uploaded, awaiting admin review
    APPROVED = "approved"        # imported from MusicBrainz, or admin-approved
    DISAPPROVED = "disapproved"  # admin-rejected; asset deleted from storage, row kept

music_video_songs = Table(
    "music_video_songs",
    Base.metadata,
    Column("music_video_id", Integer, ForeignKey("music_videos.id", ondelete="CASCADE"), primary_key=True),
    Column("song_id", Integer, ForeignKey("songs.id", ondelete="CASCADE"), primary_key=True),
)

performance_video_artists = Table(
    "performance_video_artists",
    Base.metadata,
    Column("performance_video_id", Integer, ForeignKey("performance_videos.id", ondelete="CASCADE"), primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True),
)

performance_video_songs = Table(
    "performance_video_songs",
    Base.metadata,
    Column("performance_video_id", Integer, ForeignKey("performance_videos.id", ondelete="CASCADE"), primary_key=True),
    Column("song_id", Integer, ForeignKey("songs.id", ondelete="CASCADE"), primary_key=True),
)


class MusicVideo(SearchableMixin, AdaptiveColorsMixin, Base):
    __tablename__ = "music_videos"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    youtube_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    title: Mapped[str] = mapped_column(String(500), index=True)
    number_of_songs: Mapped[int] = mapped_column(Integer)
    release_date: Mapped[str] = mapped_column(String(10), index=True)  # ISO date string
    length: Mapped[int] = mapped_column(Integer)
    youtube: Mapped[str] = mapped_column(String(500), unique=True)
    thumbnail: Mapped[str | None] = mapped_column(String(500))

    # Denormalized review distribution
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
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    # Reddit-hot: log10(reviews_count) + a "last reviewed" time term, recomputed in-tx on
    # every review post/delete (services.ratings). See app.services.popularity.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # null for rows added before 2026-11 (the column had no default then)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PerformanceVideo(SearchableMixin, AdaptiveColorsMixin, Base):
    __tablename__ = "performance_videos"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    youtube_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    title: Mapped[str] = mapped_column(String(500), index=True)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id", ondelete="SET NULL"))
    number_of_songs: Mapped[int] = mapped_column(Integer)
    release_date: Mapped[str] = mapped_column(String(10), index=True)  # ISO date string
    length: Mapped[int] = mapped_column(Integer)
    youtube: Mapped[str] = mapped_column(String(500), unique=True)
    thumbnail: Mapped[str | None] = mapped_column(String(500))

    # Denormalized review distribution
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
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    # Reddit-hot: log10(reviews_count) + a "last reviewed" time term, recomputed in-tx on
    # every review post/delete (services.ratings). See app.services.popularity.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # null for rows added before 2026-11 (the column had no default then)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Cover(Base):
    """Album artwork / single artwork. Belongs to a Project or Song via polymorphic FK."""

    __tablename__ = "covers"
    __table_args__ = (
        UniqueConstraint("content_type", "object_id", "position", name="uq_covers_entity_position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    image: Mapped[str] = mapped_column(String(500), unique=True)
    # Storage key prefix, set on user uploads so a disapproval can delete the asset.
    # Null for MusicBrainz-imported covers (uploaded via a different path).
    public_id: Mapped[str | None] = mapped_column(String(255))

    # Polymorphic target - content_type is the table name ("projects" or "songs")
    content_type: Mapped[str] = mapped_column(String(50))
    object_id: Mapped[int] = mapped_column(Integer)

    # Position 1 is reserved for the imported primary cover; user uploads start at 2.
    position: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[CoverStatus] = mapped_column(
        SQLEnum(CoverStatus, name="coverstatus"), default=CoverStatus.PENDING, index=True
    )

    # Denormalized review distribution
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
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    # Reddit-hot: log10(reviews_count) + a "last reviewed" time term, recomputed in-tx on
    # every review post/delete (services.ratings). See app.services.popularity.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    # Four adaptive background colors pre-computed at import time so clients need no
    # color math. Primary is used as a banner/card background; secondary as accent.
    primary_color_light: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark: Mapped[str] = mapped_column(String(7), default="")

    # For each background above: the text color (black/white) and the rating-star
    # color (a non-clashing yellow, or black/white when no yellow fits) to draw on it.
    primary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    primary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    primary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light_text: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_light_star: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark_text: Mapped[str] = mapped_column(String(7), default="")
    secondary_color_dark_star: Mapped[str] = mapped_column(String(7), default="")
