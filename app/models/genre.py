from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class MusicGenre(Base):
    __tablename__ = "music_genres"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), unique=True, index=True)
    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")


class ArtistGenresOrdered(Base):
    __tablename__ = "artist_genres_ordered"
    __table_args__ = (
        UniqueConstraint("artist_id", "genre_id"),
        UniqueConstraint("artist_id", "position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)


class ProjectGenresOrdered(Base):
    __tablename__ = "project_genres_ordered"
    __table_args__ = (
        UniqueConstraint("project_id", "genre_id"),
        UniqueConstraint("project_id", "position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)


class SongGenresOrdered(Base):
    __tablename__ = "song_genres_ordered"
    __table_args__ = (
        UniqueConstraint("song_id", "genre_id"),
        UniqueConstraint("song_id", "position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
