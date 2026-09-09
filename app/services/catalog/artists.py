"""Artist detail + their catalog lists (albums, singles/EPs, songs, videos, performances,
similar artists). Artist-owned catalog defaults to newest-first; callers reusing these for
"other popular by this artist" pass sort="popular"."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist, ArtistSimilarity
from app.models.genre import ArtistGenresOrdered, MusicGenre
from app.models.media import (
    MusicVideo,
    PerformanceVideo,
    music_video_songs,
    performance_video_artists,
)
from app.models.music import Project, ProjectArtist, ProjectType, Song, SongArtist
from app.schemas.common import (
    ArtistSummary,
    GenreRef,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    ProjectSummary,
    SongSummary,
)
from app.schemas.detail import ArtistCore, ArtistDetailResponse
from app.services.catalog.paging import paged
from app.services import enrichment
from app.services.catalog.builders import (
    artist_summaries,
    music_video_summaries,
    performance_summaries,
    project_summaries,
    song_summaries,
)

_ALBUM_TYPES = (ProjectType.ALBUM, ProjectType.MIXTAPE)
_SINGLE_EP_TYPES = (ProjectType.SINGLE, ProjectType.EP)


def _order_by(model, sort: str, link=None, link_col=None):
    """Newest-first for an artist's own catalog, popularity for 'more like this'.

    Songs and projects rank off their link row's mirrored columns: with the (artist_id, column
    DESC, id DESC) indexes that's a range scan straight to the page, where ordering by the entity's
    own column had to fetch every one of the artist's rows to sort them (58s for an artist with
    50k songs). Videos join through association tables and are few per artist, so they rank on
    their own columns - id as the tiebreak rather than star_average, which would force a sort of
    every candidate.
    """
    if link is not None:
        column = link.popularity_score if sort == "popular" else link.release_date
        return (column.desc(), link_col.desc())
    if sort == "popular":
        return (model.popularity_score.desc(), model.id.desc())
    return (model.release_date.desc(), model.id.desc())


async def get_artist_detail(db: AsyncSession, artist_id: int) -> ArtistDetailResponse | None:
    artist = await db.get(Artist, artist_id)
    if artist is None:
        return None
    enrichment.trigger_artist(artist)  # lazy artist-photo enrichment on a first page view
    genre_rows = (await db.execute(
        select(MusicGenre.id, MusicGenre.title)
        .join(ArtistGenresOrdered, ArtistGenresOrdered.genre_id == MusicGenre.id)
        .where(ArtistGenresOrdered.artist_id == artist_id)
        .order_by(ArtistGenresOrdered.position)
    )).all()
    genres = [GenreRef(id=gid, title=t) for gid, t in genre_rows]
    core = ArtistCore.model_validate(artist)
    return ArtistDetailResponse(**core.model_dump(), genres=genres)


# MusicBrainz secondary types that belong on the "Compilations & Live Albums" shelf rather
# than in the studio discography. Soundtracks deliberately stay under albums: a score is a
# body of new work, not a repackaging of old one.
COMPILATION_TYPES = ("Compilation", "Live")


async def list_artist_projects(
    db: AsyncSession, artist_id: int, *, kind: str, sort: str, exclude: int | None,
    limit: int, offset: int,
) -> Paginated[ProjectSummary]:
    """kind: 'album' | 'compilation' | 'single_ep' | 'all'. One ProjectArtist row per project.

    'album' is a real studio album: compilations, greatest-hits and soundtracks are the same
    ProjectType but a different thing to a listener, so they get their own shelf.
    """
    base = (
        select(Project)
        .join(ProjectArtist, ProjectArtist.project_id == Project.id)
        .where(ProjectArtist.artist_id == artist_id)
    )
    if kind == "album":
        base = base.where(
            Project.project_type.in_(_ALBUM_TYPES),
            ~Project.secondary_types.overlap(COMPILATION_TYPES),
        )
    elif kind == "compilation":
        base = base.where(
            Project.project_type.in_(_ALBUM_TYPES),
            Project.secondary_types.overlap(COMPILATION_TYPES),
        )
    elif kind == "single_ep":
        base = base.where(Project.project_type.in_(_SINGLE_EP_TYPES))
    if exclude is not None:
        base = base.where(Project.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_order_by(Project, sort, ProjectArtist, ProjectArtist.project_id),
        build=lambda page: project_summaries(db, page),
    )


async def list_artist_songs(
    db: AsyncSession, artist_id: int, *, sort: str, exclude: int | None, limit: int, offset: int
) -> Paginated[SongSummary]:
    base = (
        select(Song)
        .join(SongArtist, SongArtist.song_id == Song.id)
        .where(SongArtist.artist_id == artist_id)
    )
    if exclude is not None:
        base = base.where(Song.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_order_by(Song, sort, SongArtist, SongArtist.song_id),
        build=lambda page: song_summaries(db, page),
    )


async def list_artist_music_videos(
    db: AsyncSession, artist_id: int, *, sort: str, exclude: int | None, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    """Music videos featuring a song credited to this artist (each video once)."""
    base = (
        select(MusicVideo)
        .join(music_video_songs, music_video_songs.c.music_video_id == MusicVideo.id)
        .join(SongArtist, SongArtist.song_id == music_video_songs.c.song_id)
        .where(SongArtist.artist_id == artist_id)
        .group_by(MusicVideo.id)
    )
    if exclude is not None:
        base = base.where(MusicVideo.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_order_by(MusicVideo, sort),
        build=lambda page: music_video_summaries(page),
    )


async def list_artist_performances(
    db: AsyncSession, artist_id: int, *, sort: str, exclude: int | None, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    """Performances where this artist is a performer."""
    base = (
        select(PerformanceVideo)
        .join(
            performance_video_artists,
            performance_video_artists.c.performance_video_id == PerformanceVideo.id,
        )
        .where(performance_video_artists.c.artist_id == artist_id)
    )
    if exclude is not None:
        base = base.where(PerformanceVideo.id != exclude)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=_order_by(PerformanceVideo, sort),
        build=lambda page: performance_summaries(page),
    )


async def list_similar_artists(
    db: AsyncSession, artist_id: int, *, limit: int, offset: int
) -> Paginated[ArtistSummary]:
    """From the precomputed `artist_similarity` table (empty until similarity is
    populated), most similar first. Ranking is Jaccard of the two artists' reviewer
    crowds (raw co-review count normalized by their degrees) so superstars don't
    dominate every list."""
    base = (
        select(Artist)
        .join(ArtistSimilarity, ArtistSimilarity.other_artist_id == Artist.id)
        .where(ArtistSimilarity.artist_id == artist_id)
    )
    deg_a = await db.scalar(select(Artist.distinct_reviewers).where(Artist.id == artist_id)) or 0
    jaccard = ArtistSimilarity.score / func.nullif(
        deg_a + Artist.distinct_reviewers - ArtistSimilarity.score, 0
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(jaccard.desc().nullslast(), ArtistSimilarity.score.desc(), Artist.id.desc()),
        build=artist_summaries,
    )
