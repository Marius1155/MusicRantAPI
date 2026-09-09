"""Song detail: the track's own rating, who made it, and where it turns up."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.genre import MusicGenre, SongGenresOrdered
from app.models.media import MusicVideo, PerformanceVideo, music_video_songs, performance_video_songs
from app.models.music import Project, ProjectSong, Song, SongArtist
from app.schemas.common import (
    ArtistCredit,
    CategoryRatingOut,
    GenreRef,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    SongSummary,
)
from app.schemas.detail import SongDetailResponse
from app.services.catalog.paging import paged
from app.services import enrichment
from app.services.catalog.builders import (
    music_video_summaries,
    performance_summaries,
    project_summaries,
    song_summaries,
    _project_primary_covers,
)
from app.services.ratings import object_category_ratings


async def get_song_detail(db: AsyncSession, song_id: int) -> SongDetailResponse | None:
    song = await db.get(Song, song_id)
    if song is None:
        return None
    enrichment.trigger_songs([song])  # lazy Apple lookup for the preview clip

    resp = SongDetailResponse.model_validate(song)

    artist_rows = (await db.execute(
        select(Artist.id, Artist.name, SongArtist.position)
        .join(SongArtist, SongArtist.artist_id == Artist.id)
        .where(SongArtist.song_id == song_id)
        .order_by(SongArtist.position)
    )).all()
    resp.artists = [ArtistCredit(id=i, name=n, position=p) for i, n, p in artist_rows]

    genre_rows = (await db.execute(
        select(MusicGenre.id, MusicGenre.title)
        .join(SongGenresOrdered, SongGenresOrdered.genre_id == MusicGenre.id)
        .where(SongGenresOrdered.song_id == song_id)
        .order_by(SongGenresOrdered.position)
    )).all()
    resp.genres = [GenreRef(id=gid, title=t) for gid, t in genre_rows]

    # Every release the track is on, most popular first — the first one lends it its artwork.
    projects = (await db.execute(
        select(Project)
        .join(ProjectSong, ProjectSong.project_id == Project.id)
        .where(ProjectSong.song_id == song_id)
        .order_by(Project.popularity_score.desc(), Project.release_date.desc())
        .limit(20)
    )).scalars().all()
    resp.projects = await project_summaries(db, list(projects))
    if projects:
        covers = await _project_primary_covers(db, [projects[0].id])
        resp.cover = covers.get(projects[0].id)

    versions = _versions_query(song)
    if versions is not None:
        rows = (await db.execute(
            versions.order_by(Song.popularity_score.desc(), Song.id.desc())
            .limit(ALTERNATIVE_VERSIONS_PREVIEW)
        )).scalars().all()
        # enrich=False: these are rail cards the user mostly scrolls past, so they must not
        # each fire an Apple lookup - the same rule search follows.
        resp.alternative_versions = await song_summaries(db, list(rows), enrich=False)

    resp.categories = [
        CategoryRatingOut(**c) for c in await object_category_ratings(db, "songs", song_id)
    ]
    return resp


ALTERNATIVE_VERSIONS_PREVIEW = 12


def _versions_query(song: Song):
    """Other recordings of the same MusicBrainz work.

    The work is the song as a composition, so this is what makes Madonna's twelve "Vogue"
    recordings one song and her two "Forbidden Love"s two - see meili.normalise_dedup_key,
    which dedupes search on the same key. It is deliberately the counterpart to that: search
    shows one row per work, and this is where the versions it folded away can be found.

    Covers by other artists are included; the work is shared across artists (the "Vogue" work
    has 108 recordings by 28 of them). Ordering by popularity puts the well-known takes -
    usually the original artist's - above obscure covers without needing a second join.

    Returns None when the song has no work, which is most of the catalog: MusicBrainz only
    links about a fifth of recordings to one, though far more for well-known artists.
    """
    if not song.work_mbid:
        return None
    return select(Song).where(
        Song.work_mbid == song.work_mbid,
        Song.id != song.id,
    )


async def list_song_versions(
    db: AsyncSession, song_id: int, *, limit: int, offset: int
) -> Paginated[SongSummary]:
    song = await db.get(Song, song_id)
    base = _versions_query(song) if song is not None else None
    if base is None:
        return Paginated(items=[], total=0, limit=limit, offset=offset, has_more=False)
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(Song.popularity_score.desc(), Song.id.desc()),
        build=lambda page: song_summaries(db, list(page), enrich=False),
    )


async def list_song_music_videos(
    db: AsyncSession, song_id: int, *, limit: int, offset: int
) -> Paginated[MusicVideoSummary]:
    base = (
        select(MusicVideo)
        .join(music_video_songs, music_video_songs.c.music_video_id == MusicVideo.id)
        .where(music_video_songs.c.song_id == song_id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(MusicVideo.popularity_score.desc(), MusicVideo.id.desc()),
        build=lambda page: music_video_summaries(list(page)),
    )


async def list_song_performances(
    db: AsyncSession, song_id: int, *, limit: int, offset: int
) -> Paginated[PerformanceSummary]:
    base = (
        select(PerformanceVideo)
        .join(performance_video_songs, performance_video_songs.c.performance_video_id == PerformanceVideo.id)
        .where(performance_video_songs.c.song_id == song_id)
    )
    return await paged(
        db, base, limit=limit, offset=offset,
        order_by=(PerformanceVideo.popularity_score.desc(), PerformanceVideo.id.desc()),
        build=lambda page: performance_summaries(list(page)),
    )
