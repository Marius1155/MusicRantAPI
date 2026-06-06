from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import SearchableMixin


class Artist(SearchableMixin, Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    apple_music_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    musicbrainz_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    picture: Mapped[str] = mapped_column(String(500))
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

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")

    primary_color: Mapped[str] = mapped_column(String(7), default="")
    secondary_color: Mapped[str] = mapped_column(String(7), default="")
