import enum
from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, Enum as SQLEnum, Float, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint, desc, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.mixins import SearchableMixin

# Self-referential M2M for alternative versions
song_alternatives = Table(
    "song_alternatives",
    Base.metadata,
    Column("song_id", Integer, ForeignKey("songs.id", ondelete="CASCADE"), primary_key=True),
    Column("alternative_id", Integer, ForeignKey("songs.id", ondelete="CASCADE"), primary_key=True),
)

project_alternatives = Table(
    "project_alternatives",
    Base.metadata,
    Column("project_id", Integer, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
    Column("alternative_id", Integer, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
)


class ProjectType(str, enum.Enum):
    ALBUM = "ALBUM"
    EP = "EP"
    MIXTAPE = "MIXTAPE"
    SINGLE = "SINGLE"


class Song(SearchableMixin, Base):
    __tablename__ = "songs"
    __table_args__ = (
        # partial: only user-added songs set added_by_id, so deleting a user doesn't seq-scan
        Index("ix_songs_added_by_id", "added_by_id", postgresql_where=text("added_by_id IS NOT NULL")),
        # partial for the same reason: ~4 in 5 songs have no work, and `work_mbid = ?` can
        # never match a NULL. Serves the song page's alternative-versions list.
        Index("ix_songs_work_mbid", "work_mbid", postgresql_where=text("work_mbid IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    apple_music_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    musicbrainz_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    # Canonical ISRC (lexicographically smallest of the recording's ISRCs) - the
    # dedup key. `isrcs` keeps the full set so Apple Music can be queried by all.
    # unique only: the UNIQUE constraint's index already serves every isrc lookup, and
    # `index=True` was quietly creating a second identical btree on the same column - two
    # index writes per row on a 28M-row table for no read benefit (migration 0069).
    isrc: Mapped[str | None] = mapped_column(String(12), unique=True)
    isrcs: Mapped[list[str] | None] = mapped_column(ARRAY(String(12)))
    # MusicBrainz work this recording is *of*, set only when the recording links to exactly
    # one work. It is what separates "the same song again" from "a different song with the
    # same name": Madonna has twelve recordings of the work "Vogue" (studio, tours, edits)
    # but two distinct works both titled "Forbidden Love". Search dedupes on this - see
    # meili.normalise_dedup_key. Null when MusicBrainz has no work link, or when the
    # recording links to several (a medley), where no single work identifies it.
    work_mbid: Mapped[str | None] = mapped_column(String(36))
    # Unbounded: MusicBrainz titles run past 1000 chars (see migration 0049).
    title: Mapped[str] = mapped_column(Text, index=True)
    length: Mapped[int] = mapped_column(Integer)
    preview: Mapped[str | None] = mapped_column(String(500))
    # Last time we queried Apple Music for this song's preview/link (null = never).
    # Gates lazy re-lookups: skip Apple if checked < 30 days ago, retry otherwise.
    apple_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_date: Mapped[str] = mapped_column(String(10), index=True)  # ISO date string
    is_out: Mapped[bool] = mapped_column(default=True, index=True)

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

    # Streaming links
    spotify: Mapped[str | None] = mapped_column(String(500))
    apple_music: Mapped[str | None] = mapped_column(String(500))
    youtube_music: Mapped[str | None] = mapped_column(String(500))
    tidal: Mapped[str | None] = mapped_column(String(500))
    deezer: Mapped[str | None] = mapped_column(String(500))
    soundcloud: Mapped[str | None] = mapped_column(String(500))
    bandcamp: Mapped[str | None] = mapped_column(String(500))

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")


class SongArtist(Base):
    __tablename__ = "song_artists"
    __table_args__ = (
        UniqueConstraint("song_id", "artist_id"),
        UniqueConstraint("song_id", "position"),
        # An artist's most popular songs, straight off the index (see genre.py for the shape).
        Index("ix_song_artists_artist_popularity", "artist_id", desc("popularity_score"), desc("song_id")),
        # ...and their newest, the artist page's default order.
        Index("ix_song_artists_artist_release", "artist_id", desc("release_date"), desc("song_id")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    # Mirrors of the song's ranking fields, kept in sync by services.popularity.sync_link_rows.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    release_date: Mapped[str] = mapped_column(String(10), default="", server_default="")


class Label(Base):
    """A record label, keyed on its MusicBrainz gid.

    Keyed on the gid rather than the name deliberately. A label rename must stay a
    single-row UPDATE - if identity were the name, a rename would look like a brand new
    label and every album on it would need re-deriving, which is exactly the fan-out this
    table exists to remove. Measured on the 2026-09-07 run: 538,969 of 1,088,374 albums
    were re-derived solely because a label row's last_updated moved.
    """

    __tablename__ = "labels"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    musicbrainz_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(500), index=True)


class Project(SearchableMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        Index("ix_projects_added_by_id", "added_by_id", postgresql_where=text("added_by_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    apple_music_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    musicbrainz_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    release_group_mbid: Mapped[str | None] = mapped_column(String(36), unique=True)
    # Unbounded: MusicBrainz titles run past 1000 chars (see migration 0049).
    title: Mapped[str] = mapped_column(Text, index=True)
    # Sum of the tracks' lengths - overflows int32 even when no single track does
    # (see migration 0050).
    length: Mapped[int] = mapped_column(BigInteger, default=0)
    number_of_songs: Mapped[int] = mapped_column(Integer)
    # Declared tracklist length from MusicBrainz (sum of the chosen release's non-video
    # medium track counts). Distinct from number_of_songs, which is what we actually
    # imported - the gap is rendered as gray, unrateable placeholders. Null = unknown.
    expected_track_count: Mapped[int | None] = mapped_column(Integer)
    release_date: Mapped[str] = mapped_column(String(10), index=True)  # ISO date string
    project_type: Mapped[ProjectType] = mapped_column(
        SQLEnum(ProjectType, name="projecttype"), index=True
    )
    label_id: Mapped[int | None] = mapped_column(
        ForeignKey("labels.id", ondelete="SET NULL"), index=True
    )
    # lazy="joined", not the default. Lazy loading a relationship under asyncio raises
    # MissingGreenlet at runtime, so this has to be eager - and making it eager *here*
    # rather than per-query means no future code path can forget it. The cost is a LEFT
    # JOIN to a 348k-row table that stays cached; the detail endpoint already joins
    # artists (1.9M) and songs (28M).
    label: Mapped["Label | None"] = relationship(lazy="joined")
    barcode: Mapped[str | None] = mapped_column(String(20))  # UPC/EAN from the chosen release; used for lazy Apple album lookups
    # Last time we queried Apple Music for this album's link (null = never). Same 30-day gating as Song.
    apple_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last time we tried to fetch/upload this album's cover (null = never). Gates lazy cover uploads.
    cover_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # MusicBrainz release-group secondary types ("Compilation", "Live", "Soundtrack", "Remix"...).
    # Orthogonal to project_type, which only says album/EP/single: a compilation IS an album.
    # Stored as the raw MB names so a new split (live albums, soundtracks) needs no migration.
    secondary_types: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), default=list, server_default="{}"
    )
    # Hash of the mirror rows this album was last derived from; a dump sync skips the album
    # when it still matches (see derive._rg_fingerprint).
    derive_fingerprint: Mapped[str | None] = mapped_column(String(32))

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

    # Streaming links
    spotify: Mapped[str | None] = mapped_column(String(500))
    apple_music: Mapped[str | None] = mapped_column(String(500))
    youtube_music: Mapped[str | None] = mapped_column(String(500))
    tidal: Mapped[str | None] = mapped_column(String(500))
    deezer: Mapped[str | None] = mapped_column(String(500))
    soundcloud: Mapped[str | None] = mapped_column(String(500))
    bandcamp: Mapped[str | None] = mapped_column(String(500))

    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    is_featured: Mapped[bool] = mapped_column(default=False, index=True)
    featured_message: Mapped[str] = mapped_column(Text, default="")


    @property
    def record_label(self) -> str | None:
        """The label's name, read through the relationship.

        Was a varchar copied onto every project, which meant a rename could only reach us
        by re-deriving every album on that label - half of the 2026-09-07 run. Kept as the
        property name so the API response and the mobile client are unchanged.
        """
        return self.label.name if self.label else None


class ProjectArtist(Base):
    __tablename__ = "project_artists"
    __table_args__ = (
        UniqueConstraint("project_id", "artist_id"),
        UniqueConstraint("project_id", "position"),
        # An artist's most popular projects, straight off the index (see genre.py for the shape).
        Index("ix_project_artists_artist_popularity", "artist_id", desc("popularity_score"), desc("project_id")),
        # ...and their newest, the artist page's default order.
        Index("ix_project_artists_artist_release", "artist_id", desc("release_date"), desc("project_id")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    # Mirrors of the project's ranking fields, kept in sync by services.popularity.sync_link_rows.
    popularity_score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    release_date: Mapped[str] = mapped_column(String(10), default="", server_default="")


class ProjectSong(Base):
    __tablename__ = "project_songs"
    __table_args__ = (
        UniqueConstraint("project_id", "song_id"),
        UniqueConstraint("project_id", "disc_number", "position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    disc_number: Mapped[int] = mapped_column(Integer, default=1)
