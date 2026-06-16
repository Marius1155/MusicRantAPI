from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import AdaptiveColorsMixin, SearchableMixin


class Artist(SearchableMixin, AdaptiveColorsMixin, Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    apple_music_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    musicbrainz_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    picture: Mapped[str] = mapped_column(String(500))
    artist_photo_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Apple artwork URL the current picture came from, so a refresh can skip re-uploading
    # an unchanged image (re-process only when Apple's artwork actually changed).
    apple_artwork_src: Mapped[str | None] = mapped_column(String(500))
    bio: Mapped[str] = mapped_column(Text, default="")
    wikipedia: Mapped[str | None] = mapped_column(String(500))
    pronouns: Mapped[str] = mapped_column(String(100), default="")
    birthdate: Mapped[str | None] = mapped_column(String(10))  # stored as ISO date string
    origin: Mapped[str] = mapped_column(String(200), default="")
    gender: Mapped[str | None] = mapped_column(String(50))  # from the MusicBrainz gender table

    # Social links
    website: Mapped[str | None] = mapped_column(String(500))
    facebook: Mapped[str | None] = mapped_column(String(500))
    instagram: Mapped[str | None] = mapped_column(String(500))
    twitter: Mapped[str | None] = mapped_column(String(500))
    tiktok: Mapped[str | None] = mapped_column(String(500))
    youtube_channel: Mapped[str | None] = mapped_column(String(500))

    # Streaming links
    spotify: Mapped[str | None] = mapped_column(String(500))
    apple_music: Mapped[str | None] = mapped_column(String(500))
    youtube_music: Mapped[str | None] = mapped_column(String(500))
    tidal: Mapped[str | None] = mapped_column(String(500))
    deezer: Mapped[str | None] = mapped_column(String(500))
    soundcloud: Mapped[str | None] = mapped_column(String(500))
    bandcamp: Mapped[str | None] = mapped_column(String(500))

    # Aggregated rating averages
    star_average: Mapped[float] = mapped_column(Float, default=0.0)
    projects_star_average: Mapped[float] = mapped_column(Float, default=0.0)
    songs_star_average: Mapped[float] = mapped_column(Float, default=0.0)
    music_videos_star_average: Mapped[float] = mapped_column(Float, default=0.0)
    performances_star_average: Mapped[float] = mapped_column(Float, default=0.0)
    covers_star_average: Mapped[float] = mapped_column(Float, default=0.0)

    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    # Distinct users who've reviewed any of this artist's music. The denominator that
    # normalizes co-review similarity (Jaccard) so superstars don't look similar to all.
    distinct_reviewers: Mapped[int] = mapped_column(Integer, default=0)
    # Count of reviewable entities credited to this artist (projects + songs). The
    # denominator in the discovery affinity formula. Refreshed by scripts/backfill_catalog_size.py.
    catalog_size: Mapped[int] = mapped_column(Integer, default=0)

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")


class ArtistSimilarity(Base):
    """Directioned top-K similar artists (a row per (artist, other) ordered pair, both
    directions stored) so "similar to artist X" is one indexed read. Source of truth in
    Postgres; we keep only the top scorers per artist, not the full N^2 matrix."""

    __tablename__ = "artist_similarity"
    __table_args__ = (
        UniqueConstraint("artist_id", "other_artist_id", name="uq_artist_similarity_pair"),
        Index("ix_artist_similarity_artist_score", "artist_id", "score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"))
    other_artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float, default=0.0)
