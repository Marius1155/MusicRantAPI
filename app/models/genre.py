from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, desc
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
        # "Top of genre X" is a range scan on this: the genre picks the slice, the score orders
        # it, the id makes the order total. Nothing sorts, at any page depth.
        Index("ix_artist_genres_genre_popularity", "genre_id", desc("popularity_score"), desc("artist_id")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    # Mirror of artists.popularity_score, kept in sync by services.popularity.propagate.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class ProjectGenresOrdered(Base):
    __tablename__ = "project_genres_ordered"
    __table_args__ = (
        UniqueConstraint("project_id", "genre_id"),
        UniqueConstraint("project_id", "position"),
        Index("ix_project_genres_genre_popularity", "genre_id", desc("popularity_score"), desc("project_id")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    # Mirror of projects.popularity_score, kept in sync by services.popularity.propagate.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class SongGenresOrdered(Base):
    __tablename__ = "song_genres_ordered"
    __table_args__ = (
        UniqueConstraint("song_id", "genre_id"),
        UniqueConstraint("song_id", "position"),
        Index("ix_song_genres_genre_popularity", "genre_id", desc("popularity_score"), desc("song_id")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    genre_id: Mapped[int] = mapped_column(ForeignKey("music_genres.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    # Mirror of songs.popularity_score, kept in sync by services.popularity.propagate.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
