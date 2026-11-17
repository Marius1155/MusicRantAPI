"""Resolve the objects referenced by a post's ordering into display cards.

An ordering item is just (content_type, object_id); the client needs a title, an image,
and (for music types) the credited artists to render it. This batches one query per
relationship per content type so a 50-item ordering stays cheap.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import (
    Cover, CoverStatus, MusicVideo, PerformanceVideo,
    music_video_songs, performance_video_artists,
)
from app.models.music import Project, ProjectArtist, Song, SongArtist
from app.schemas.common import ArtistRef, Colors12, OrderingObject


async def resolve_orderings(
    db: AsyncSession, items
) -> dict[tuple[str, int], OrderingObject]:
    """Map each (content_type, object_id) in `items` to its display card. Unknown or
    missing objects are simply omitted (the client falls back to a plain link)."""
    by_type: dict[str, list[int]] = defaultdict(list)
    for it in items:
        by_type[it.content_type].append(it.object_id)
    out: dict[tuple[str, int], OrderingObject] = {}
    for ct, ids in by_type.items():
        handler = _HANDLERS.get(ct)
        if handler is not None:
            out.update(await handler(db, ids))
    return out


# Shared lookups

async def _project_artists(db: AsyncSession, ids: list[int]) -> dict[int, list[ArtistRef]]:
    if not ids:
        return {}
    rows = (await db.execute(
        select(ProjectArtist.project_id, Artist.id, Artist.name)
        .join(Artist, Artist.id == ProjectArtist.artist_id)
        .where(ProjectArtist.project_id.in_(ids))
        .order_by(ProjectArtist.project_id, ProjectArtist.position)
    )).all()
    out: dict[int, list[ArtistRef]] = defaultdict(list)
    for pid, aid, name in rows:
        out[pid].append(ArtistRef(id=aid, name=name))
    return out


async def _song_artists(db: AsyncSession, ids: list[int]) -> dict[int, list[ArtistRef]]:
    if not ids:
        return {}
    rows = (await db.execute(
        select(SongArtist.song_id, Artist.id, Artist.name)
        .join(Artist, Artist.id == SongArtist.artist_id)
        .where(SongArtist.song_id.in_(ids))
        .order_by(SongArtist.song_id, SongArtist.position)
    )).all()
    out: dict[int, list[ArtistRef]] = defaultdict(list)
    for sid, aid, name in rows:
        out[sid].append(ArtistRef(id=aid, name=name))
    return out


async def _project_covers(db: AsyncSession, ids: list[int]) -> dict[int, Cover]:
    """The approved position-1 cover per project (the imported primary art)."""
    if not ids:
        return {}
    rows = (await db.execute(
        select(Cover).where(
            Cover.content_type == "projects",
            Cover.object_id.in_(ids),
            Cover.position == 1,
            Cover.status == CoverStatus.APPROVED,
        )
    )).scalars().all()
    return {c.object_id: c for c in rows}


def _palette(source) -> Colors12 | None:
    """The 12 colors off any cover/entity that carries them; None if never extracted."""
    if source is None or not getattr(source, "primary_color_light", ""):
        return None
    return Colors12.model_validate(source, from_attributes=True)


# Per-type handlers

async def _projects(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(Project).where(Project.id.in_(ids)))).scalars().all()
    artists = await _project_artists(db, ids)
    covers = await _project_covers(db, ids)
    return {
        ("projects", p.id): OrderingObject(
            title=p.title,
            image=covers[p.id].image if p.id in covers else None,
            artists=artists.get(p.id, []),
            colors=_palette(covers.get(p.id)),
        )
        for p in rows
    }


async def _songs(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(Song).where(Song.id.in_(ids)))).scalars().all()
    artists = await _song_artists(db, ids)
    # a song has no art of its own; borrow the best project's cover
    from app.services.catalog.builders import _song_best_projects
    best = await _song_best_projects(db, ids)
    covers = await _project_covers(db, list(set(best.values())))
    out: dict[tuple[str, int], OrderingObject] = {}
    for s in rows:
        pid = best.get(s.id)
        cover = covers.get(pid) if pid else None
        out[("songs", s.id)] = OrderingObject(
            title=s.title, image=cover.image if cover else None, artists=artists.get(s.id, []),
            project_id=pid, colors=_palette(cover),
        )
    return out


async def _covers(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(
        select(Cover).where(Cover.id.in_(ids), Cover.status == CoverStatus.APPROVED)
    )).scalars().all()
    proj_ids = [c.object_id for c in rows if c.content_type == "projects"]
    song_ids = [c.object_id for c in rows if c.content_type == "songs"]
    projects = {p.id: p for p in (await db.execute(
        select(Project).where(Project.id.in_(proj_ids))
    )).scalars().all()} if proj_ids else {}
    songs = {s.id: s for s in (await db.execute(
        select(Song).where(Song.id.in_(song_ids))
    )).scalars().all()} if song_ids else {}
    p_artists = await _project_artists(db, proj_ids)
    s_artists = await _song_artists(db, song_ids)
    out: dict[tuple[str, int], OrderingObject] = {}
    for c in rows:
        if c.content_type == "songs":
            song = songs.get(c.object_id)
            title = song.title if song else ""
            artists = s_artists.get(c.object_id, [])
        else:
            proj = projects.get(c.object_id)
            title = proj.title if proj else ""
            artists = p_artists.get(c.object_id, [])
        out[("covers", c.id)] = OrderingObject(
            title=title, image=c.image, artists=artists, colors=_palette(c),
        )
    return out


async def _mv_artists(db: AsyncSession, ids: list[int]) -> dict[int, list[ArtistRef]]:
    """Artists credited on a music video's songs (deduped, in credit order)."""
    if not ids:
        return {}
    rows = (await db.execute(
        select(
            music_video_songs.c.music_video_id, Artist.id, Artist.name,
            func.min(SongArtist.position).label("pos"),
        )
        .join(SongArtist, SongArtist.song_id == music_video_songs.c.song_id)
        .join(Artist, Artist.id == SongArtist.artist_id)
        .where(music_video_songs.c.music_video_id.in_(ids))
        .group_by(music_video_songs.c.music_video_id, Artist.id, Artist.name)
        .order_by(music_video_songs.c.music_video_id, "pos")
    )).all()
    out: dict[int, list[ArtistRef]] = defaultdict(list)
    for mid, aid, name, _pos in rows:
        out[mid].append(ArtistRef(id=aid, name=name))
    return out


async def _music_videos(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(MusicVideo).where(MusicVideo.id.in_(ids)))).scalars().all()
    artists = await _mv_artists(db, ids)
    return {
        ("music_videos", m.id): OrderingObject(
            title=m.title, image=m.thumbnail, artists=artists.get(m.id, []),
            colors=_palette(m),
        )
        for m in rows
    }


async def _perf_artists(db: AsyncSession, ids: list[int]) -> dict[int, list[ArtistRef]]:
    if not ids:
        return {}
    rows = (await db.execute(
        select(performance_video_artists.c.performance_video_id, Artist.id, Artist.name)
        .join(Artist, Artist.id == performance_video_artists.c.artist_id)
        .where(performance_video_artists.c.performance_video_id.in_(ids))
    )).all()
    out: dict[int, list[ArtistRef]] = defaultdict(list)
    for pid, aid, name in rows:
        out[pid].append(ArtistRef(id=aid, name=name))
    return out


async def _performances(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(
        select(PerformanceVideo).where(PerformanceVideo.id.in_(ids))
    )).scalars().all()
    artists = await _perf_artists(db, ids)
    return {
        ("performance_videos", p.id): OrderingObject(
            title=p.title, image=p.thumbnail, artists=artists.get(p.id, []),
            colors=_palette(p),
        )
        for p in rows
    }


async def _events(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(Event).where(Event.id.in_(ids)))).scalars().all()
    return {
        ("events", e.id): OrderingObject(title=e.name, image=e.picture, colors=_palette(e))
        for e in rows
    }


async def _event_series(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(EventSeries).where(EventSeries.id.in_(ids)))).scalars().all()
    return {
        ("event_series", s.id): OrderingObject(
            title=s.name, image=s.picture, colors=_palette(s),
        )
        for s in rows
    }


async def _artists(db: AsyncSession, ids: list[int]) -> dict[tuple[str, int], OrderingObject]:
    rows = (await db.execute(select(Artist).where(Artist.id.in_(ids)))).scalars().all()
    return {
        ("artists", a.id): OrderingObject(
            title=a.name, image=a.picture or None, colors=_palette(a),
        )
        for a in rows
    }


_HANDLERS = {
    "projects": _projects,
    "songs": _songs,
    "covers": _covers,
    "music_videos": _music_videos,
    "performance_videos": _performances,
    "events": _events,
    "event_series": _event_series,
    "artists": _artists,
}
