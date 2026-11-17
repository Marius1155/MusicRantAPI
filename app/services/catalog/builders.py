"""Batched assembly of card summaries from ORM rows.

Each builder takes already-fetched model instances (in the order they should appear)
and enriches them with the few extra joins a card needs (artists, top genre, primary
cover), using one query per relationship to avoid N+1s. Order is always preserved.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.genre import MusicGenre, SongGenresOrdered
from app.models.media import Cover, CoverStatus, MusicVideo, PerformanceVideo
from app.models.music import Project, ProjectArtist, ProjectSong, Song, SongArtist
from app.services import enrichment
from app.schemas.common import (
    ArtistCredit,
    ArtistRef,
    ArtistSummary,
    CoverRef,
    EventSummary,
    EventSeriesSummary,
    GenreRef,
    MusicVideoSummary,
    PerformanceSummary,
    ProjectSummary,
    SongSummary,
)


async def _song_artists(db: AsyncSession, song_ids: list[int]) -> dict[int, list[ArtistCredit]]:
    if not song_ids:
        return {}
    rows = (await db.execute(
        select(SongArtist.song_id, Artist.id, Artist.name, SongArtist.position)
        .join(Artist, Artist.id == SongArtist.artist_id)
        .where(SongArtist.song_id.in_(song_ids))
        .order_by(SongArtist.song_id, SongArtist.position)
    )).all()
    out: dict[int, list[ArtistCredit]] = defaultdict(list)
    for sid, aid, name, pos in rows:
        out[sid].append(ArtistCredit(id=aid, name=name, position=pos))
    return out


async def _song_top_genres(db: AsyncSession, song_ids: list[int]) -> dict[int, GenreRef]:
    if not song_ids:
        return {}
    rows = (await db.execute(
        select(SongGenresOrdered.song_id, MusicGenre.id, MusicGenre.title)
        .join(MusicGenre, MusicGenre.id == SongGenresOrdered.genre_id)
        .where(SongGenresOrdered.song_id.in_(song_ids), SongGenresOrdered.position == 1)
    )).all()
    return {sid: GenreRef(id=gid, title=title) for sid, gid, title in rows}


async def _song_best_projects(db: AsyncSession, song_ids: list[int]) -> dict[int, int]:
    """Per song, the id of the project it appears on that has the most songs (album over
    single/compilation). The client opens this when a song is tapped (songs have no detail)."""
    if not song_ids:
        return {}
    # DISTINCT ON keeps one row per song in the database. A hit that sits on thousands of
    # releases otherwise sent every one of those rows back just to keep the first.
    rows = (await db.execute(
        select(ProjectSong.song_id, Project.id)
        .join(Project, Project.id == ProjectSong.project_id)
        .where(ProjectSong.song_id.in_(song_ids))
        .distinct(ProjectSong.song_id)
        .order_by(ProjectSong.song_id, Project.number_of_songs.desc(), Project.id)
    )).all()
    return {sid: pid for sid, pid in rows}


async def song_summaries(
    db: AsyncSession, songs: list[Song], *, enrich: bool = True
) -> list[SongSummary]:
    """Songs (in the given order) with their credited artists, top genre, and best project."""
    if enrich:
        enrichment.trigger_songs(songs)  # lazy Apple enrichment when a song surfaces
    ids = [s.id for s in songs]
    artists = await _song_artists(db, ids)
    genres = await _song_top_genres(db, ids)
    projects = await _song_best_projects(db, ids)
    covers = await _project_primary_covers(db, list(set(projects.values())))
    return [
        SongSummary(
            id=s.id, title=s.title, length=s.length, preview=s.preview,
            release_date=s.release_date, is_out=s.is_out,
            reviews_count=s.reviews_count, star_average=s.star_average,
            artists=artists.get(s.id, []), top_genre=genres.get(s.id),
            project_id=projects.get(s.id),
            cover=covers.get(projects[s.id]) if projects.get(s.id) else None,
        )
        for s in songs
    ]


async def _project_artists(db: AsyncSession, project_ids: list[int]) -> dict[int, list[ArtistRef]]:
    if not project_ids:
        return {}
    rows = (await db.execute(
        select(ProjectArtist.project_id, Artist.id, Artist.name)
        .join(Artist, Artist.id == ProjectArtist.artist_id)
        .where(ProjectArtist.project_id.in_(project_ids))
        .order_by(ProjectArtist.project_id, ProjectArtist.position)
    )).all()
    out: dict[int, list[ArtistRef]] = defaultdict(list)
    for pid, aid, name in rows:
        out[pid].append(ArtistRef(id=aid, name=name))
    return out


async def _project_primary_covers(db: AsyncSession, project_ids: list[int]) -> dict[int, CoverRef]:
    """The approved position-1 cover per project (the imported primary art)."""
    if not project_ids:
        return {}
    rows = (await db.execute(
        select(Cover).where(
            Cover.content_type == "projects",
            Cover.object_id.in_(project_ids),
            Cover.position == 1,
            Cover.status == CoverStatus.APPROVED,
        )
    )).scalars().all()
    return {c.object_id: CoverRef.model_validate(c) for c in rows}


async def project_summaries(
    db: AsyncSession, projects: list[Project], *, enrich: bool = True
) -> list[ProjectSummary]:
    if enrich:
        enrichment.trigger_projects(projects)  # lazy cover + Apple enrichment when a project surfaces
    ids = [p.id for p in projects]
    artists = await _project_artists(db, ids)
    covers = await _project_primary_covers(db, ids)
    out: list[ProjectSummary] = []
    for p in projects:
        s = ProjectSummary.model_validate(p)
        s.artists = artists.get(p.id, [])
        s.cover = covers.get(p.id)
        out.append(s)
    return out


def artist_summaries(artists: list[Artist], *, enrich: bool = True) -> list[ArtistSummary]:
    if enrich:
        enrichment.trigger_artists(artists)  # lazy artist-photo enrichment when an artist surfaces
    return [ArtistSummary.model_validate(a) for a in artists]


def music_video_summaries(mvs: list[MusicVideo]) -> list[MusicVideoSummary]:
    return [MusicVideoSummary.model_validate(m) for m in mvs]


def performance_summaries(perfs: list[PerformanceVideo]) -> list[PerformanceSummary]:
    return [PerformanceSummary.model_validate(p) for p in perfs]


def event_summaries(events: list[Event]) -> list[EventSummary]:
    return [EventSummary.model_validate(e) for e in events]


def event_series_summaries(series: list[EventSeries]) -> list[EventSeriesSummary]:
    return [EventSeriesSummary.model_validate(s) for s in series]
