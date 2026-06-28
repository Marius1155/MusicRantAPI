"""Assembly for the blended music search: turn the ranked (type, id) list from fts into
card summaries, loading each type in one batch and reassembling in relevance order."""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.schemas.search import MusicSearchItem
from app.search import fts
from app.services.catalog import builders

# content_type -> the MusicSearchItem field its summary goes in
_FIELD = {
    "songs": "song",
    "projects": "project",
    "artists": "artist",
    "music_videos": "music_video",
    "performance_videos": "performance",
    "events": "event",
    "event_series": "event_series",
}


async def _summaries_by_id(db: AsyncSession, content_type: str, ids: list[int]) -> dict[int, object]:
    # Search must not fire lazy enrichment: a search surfaces many cards the user scrolls
    # past, so enriching them all would fetch a ton of covers/Apple/photos for nothing.
    # Enrichment is triggered on the detail view instead (enrich=False here).
    if content_type == "songs":
        rows = (await db.execute(select(Song).where(Song.id.in_(ids)))).scalars().all()
        items = await builders.song_summaries(db, rows, enrich=False)
    elif content_type == "projects":
        rows = (await db.execute(select(Project).where(Project.id.in_(ids)))).scalars().all()
        items = await builders.project_summaries(db, rows, enrich=False)
    elif content_type == "artists":
        rows = (await db.execute(select(Artist).where(Artist.id.in_(ids)))).scalars().all()
        items = builders.artist_summaries(rows, enrich=False)
    elif content_type == "music_videos":
        rows = (await db.execute(select(MusicVideo).where(MusicVideo.id.in_(ids)))).scalars().all()
        items = builders.music_video_summaries(rows)
    elif content_type == "performance_videos":
        rows = (await db.execute(select(PerformanceVideo).where(PerformanceVideo.id.in_(ids)))).scalars().all()
        items = builders.performance_summaries(rows)
    elif content_type == "events":
        rows = (await db.execute(select(Event).where(Event.id.in_(ids)))).scalars().all()
        items = builders.event_summaries(rows)
    elif content_type == "event_series":
        rows = (await db.execute(select(EventSeries).where(EventSeries.id.in_(ids)))).scalars().all()
        items = builders.event_series_summaries(rows)
    else:
        return {}
    return {s.id: s for s in items}


async def music_search(
    db: AsyncSession, query: str, *, limit: int, offset: int
) -> tuple[list[MusicSearchItem], bool]:
    """Return blended music cards in relevance order plus a has_more flag."""
    ranked = await fts.search_music(db, query, limit=limit + 1, offset=offset)
    has_more = len(ranked) > limit
    ranked = ranked[:limit]

    ids_by_type: dict[str, list[int]] = defaultdict(list)
    for content_type, obj_id in ranked:
        ids_by_type[content_type].append(obj_id)

    summaries: dict[str, dict[int, object]] = {}
    for content_type, ids in ids_by_type.items():
        summaries[content_type] = await _summaries_by_id(db, content_type, ids)

    items: list[MusicSearchItem] = []
    for content_type, obj_id in ranked:
        summary = summaries.get(content_type, {}).get(obj_id)
        if summary is not None:
            items.append(MusicSearchItem(type=content_type, **{_FIELD[content_type]: summary}))
    return items, has_more
