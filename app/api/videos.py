"""Music video + performance import from YouTube links (subscribers).

Two steps: POST /youtube/resolve fetches preview metadata (1 quota unit); the client edits
the title / picks songs / picks performers + event, then POSTs the create endpoint, which
hits no quota. Colors come from the thumbnail via ColourThief. Accepted immediately.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_premium
from app.core.cache import cache_detail
from app.core.config import settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations.youtube import (
    YoutubeError,
    extract_thumbnail_colors,
    extract_video_id,
    fetch_video_metadata,
    thumbnail_url,
    watch_url,
)
from app.models.artist import Artist
from app.models.event import Event
from app.models.media import (
    MusicVideo,
    PerformanceVideo,
    music_video_songs,
    performance_video_artists,
    performance_video_songs,
)
from app.models.mixins import build_search_text
from app.models.music import Song, SongArtist
from app.models.user import User
from app.services import youtube_budget
from app.schemas.video import (
    MusicVideoCreateRequest,
    MusicVideoResponse,
    PerformanceCreateRequest,
    PerformanceResponse,
    YoutubeResolveRequest,
    YoutubeResolveResponse,
)
from app.schemas.common import (
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    ProjectSummary,
)
from app.schemas.detail import MusicVideoDetailResponse, PerformanceDetailResponse
from app.services.catalog import videos as detail_svc
from app.services.events import resolve_or_create_event
from app.workers import search_tasks

logger = logging.getLogger(__name__)

router = APIRouter(tags=["videos"])

_cache = [Depends(cache_detail())]


def _join_names(items: list[str]) -> str:
    """['A', 'B', 'C'] -> 'A, B & C'."""
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} & {items[-1]}"


async def _ordered_titles(db: AsyncSession, model, id_col, ids: list[int]) -> list[str]:
    """Names/titles for the given ids, in the order the ids were given (missing -> error)."""
    rows = dict((await db.execute(
        select(id_col, model.name if hasattr(model, "name") else model.title).where(id_col.in_(ids))
    )).all())
    missing = [i for i in ids if i not in rows]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown ids: {missing}"
        )
    return [rows[i] for i in ids]


async def _check_video_dupe(db: AsyncSession, youtube_id: str, *, this_model, other_model, other_label: str):
    """Return an existing same-type video (re-add is idempotent), or raise 409 if this
    video is already imported as the other type (a video is one or the other, never both)."""
    existing = await db.scalar(select(this_model).where(this_model.youtube_id == youtube_id))
    if existing is not None:
        return existing
    if await db.scalar(select(other_model.id).where(other_model.youtube_id == youtube_id)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This video is already imported as a {other_label}.",
        )
    return None


@router.post(
    "/youtube/resolve",
    response_model=YoutubeResolveResponse,
    dependencies=[Depends(rate_limit(60, 300, "ytresolve"))],
)
async def resolve_youtube(
    data: YoutubeResolveRequest,
    user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    """Preview metadata for a pasted YouTube link. Costs 1 quota unit only when the video is
    neither in the catalog nor resolved in the last day (D9)."""
    try:
        video_id = extract_video_id(data.url)
    except YoutubeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    # Already in the catalog: answer from our row, no YouTube call.
    for model, kind in ((MusicVideo, "music_video"), (PerformanceVideo, "performance")):
        row = await db.scalar(select(model).where(model.youtube_id == video_id))
        if row is not None:
            return YoutubeResolveResponse(
                youtube_id=video_id,
                youtube_url=row.youtube or watch_url(video_id),
                title=row.title,
                channel_name="",  # never stored (YouTube ToS)
                release_date=row.release_date,
                duration_ms=row.length,
                thumbnail_url=row.thumbnail or thumbnail_url(video_id),
                existing_type=kind,
                existing_id=row.id,
            )

    meta = await youtube_budget.cached_metadata(video_id)
    if meta is None:
        try:
            mine, everyone = await youtube_budget.reserve(user)
        except youtube_budget.ResolveRefused as exc:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
        try:
            meta = await fetch_video_metadata(video_id)
        except YoutubeError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        await youtube_budget.cache_metadata(video_id, meta)
        await _after_reserve(db, user, mine, everyone)
    return YoutubeResolveResponse(**meta)


async def _after_reserve(db: AsyncSession, user: User, mine: int, everyone: int) -> None:
    """Exact-count crossings fire once each, however many requests race (INCR is atomic)."""
    from app.workers.notification_tasks import (
        enqueue_contributor_review_alert, enqueue_quota_warning,
    )
    if mine == settings.YT_RESOLVE_SOFT_LIMIT and not user.trusted_contributor_at:
        if await youtube_budget.flag_for_review(db, user.id):
            enqueue_contributor_review_alert(user.id, mine)
    if everyone == settings.YT_RESOLVE_GLOBAL_WARN:
        enqueue_quota_warning(everyone)


@router.post(
    "/music-videos",
    response_model=MusicVideoResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(60, 300, "mvcreate"))],
)
async def create_music_video(
    data: MusicVideoCreateRequest,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    song_ids = list(dict.fromkeys(data.song_ids))  # dedupe, preserve order
    if not song_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Pick at least one song.")

    # External work first, so no DB connection is held during the thumbnail download.
    colors = await extract_thumbnail_colors(data.youtube_id)

    existing = await _check_video_dupe(
        db, data.youtube_id, this_model=MusicVideo,
        other_model=PerformanceVideo, other_label="performance",
    )
    if existing is not None:
        return existing  # already imported as a music video -> idempotent

    song_titles = await _ordered_titles(db, Song, Song.id, song_ids)
    artist_names = list((await db.execute(
        select(Artist.name).join(SongArtist, SongArtist.artist_id == Artist.id)
        .where(SongArtist.song_id.in_(song_ids)).distinct()
    )).scalars())

    mv = MusicVideo(
        youtube_id=data.youtube_id,
        youtube=watch_url(data.youtube_id),
        title=data.title,
        release_date=data.release_date,
        length=data.duration_ms,
        number_of_songs=len(song_ids),
        thumbnail=thumbnail_url(data.youtube_id),
        search_text=build_search_text(data.title, *song_titles, *artist_names),
        added_by_id=current_user.id,
        **colors,
    )
    db.add(mv)
    try:
        await db.flush()
        await db.execute(
            music_video_songs.insert(),
            [{"music_video_id": mv.id, "song_id": sid} for sid in song_ids],
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This video has already been added."
        )
    await db.refresh(mv)
    search_tasks.enqueue_catalog_row_sync("music_videos", mv.id)
    return mv


@router.post(
    "/performances",
    response_model=PerformanceResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(60, 300, "perfcreate"))],
)
async def create_performance(
    data: PerformanceCreateRequest,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    song_ids = list(dict.fromkeys(data.song_ids))      # dedupe, preserve order
    artist_ids = list(dict.fromkeys(data.artist_ids))
    if not song_ids or not artist_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Pick at least one performer and one song."
        )

    # External work first, so no DB connection is held during the thumbnail download.
    colors = await extract_thumbnail_colors(data.youtube_id)

    existing = await _check_video_dupe(
        db, data.youtube_id, this_model=PerformanceVideo,
        other_model=MusicVideo, other_label="music video",
    )
    if existing is not None:
        return existing  # already imported as a performance -> idempotent (no event created)

    artist_names = await _ordered_titles(db, Artist, Artist.id, artist_ids)
    song_titles = await _ordered_titles(db, Song, Song.id, song_ids)

    event = await resolve_or_create_event(
        db,
        event_id=data.event_id, event_name=data.event_name, event_date=data.event_date,
        event_type=data.event_type, event_location=data.event_location,
        event_series_id=data.event_series_id, event_series_name=data.event_series_name,
        user_id=current_user.id,
    )

    title = f"{_join_names(artist_names)} performing {_join_names(song_titles)}"
    if event is not None:
        title = f"{title} ({event.name})"
    title = title[:500]  # the column's width; many performers and songs can run past it

    pv = PerformanceVideo(
        youtube_id=data.youtube_id,
        youtube=watch_url(data.youtube_id),
        title=title,
        release_date=data.release_date,
        length=data.duration_ms,
        number_of_songs=len(song_ids),
        thumbnail=thumbnail_url(data.youtube_id),
        event_id=event.id if event else None,
        search_text=build_search_text(
            title, *artist_names, *song_titles, event.name if event else None
        ),
        added_by_id=current_user.id,
        **colors,
    )
    db.add(pv)
    try:
        await db.flush()
        await db.execute(
            performance_video_songs.insert(),
            [{"performance_video_id": pv.id, "song_id": sid} for sid in song_ids],
        )
        await db.execute(
            performance_video_artists.insert(),
            [{"performance_video_id": pv.id, "artist_id": aid} for aid in artist_ids],
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This video has already been added."
        )
    await db.refresh(pv)
    search_tasks.enqueue_catalog_row_sync("performance_videos", pv.id)
    # The event (and its series) may have been created inline by resolve_or_create_event, in
    # this same transaction - so they are only now committed and indexable. Syncing an event
    # that already existed is a harmless no-op re-index, which is cheaper than threading
    # "did I create this?" back out of the resolver.
    if pv.event_id is not None:
        search_tasks.enqueue_catalog_row_sync("events", pv.event_id)
        if event is not None and event.series_id is not None:
            search_tasks.enqueue_catalog_row_sync("event_series", event.series_id)
    return pv


# Public detail views (CDN-cacheable)

@router.get("/music-videos/{mv_id}", response_model=MusicVideoDetailResponse, dependencies=_cache)
async def music_video_detail(mv_id: int, db: AsyncSession = Depends(get_db)):
    mv = await detail_svc.get_music_video_detail(db, mv_id)
    if mv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Music video not found.")
    return mv


@router.get(
    "/music-videos/{mv_id}/projects",
    response_model=Paginated[ProjectSummary],
    dependencies=_cache,
)
async def music_video_projects(
    mv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_mv_projects(db, mv_id, limit=limit, offset=offset)


@router.get(
    "/music-videos/{mv_id}/related-music-videos",
    response_model=Paginated[MusicVideoSummary],
    dependencies=_cache,
)
async def music_video_related(
    mv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_mv_related_music_videos(db, mv_id, limit=limit, offset=offset)


@router.get(
    "/music-videos/{mv_id}/performances",
    response_model=Paginated[PerformanceSummary],
    dependencies=_cache,
)
async def music_video_performances(
    mv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_mv_performances(db, mv_id, limit=limit, offset=offset)


@router.get("/performances/{pv_id}", response_model=PerformanceDetailResponse, dependencies=_cache)
async def performance_detail(pv_id: int, db: AsyncSession = Depends(get_db)):
    pv = await detail_svc.get_performance_detail(db, pv_id)
    if pv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Performance not found.")
    return pv


@router.get(
    "/performances/{pv_id}/projects",
    response_model=Paginated[ProjectSummary],
    dependencies=_cache,
)
async def performance_projects(
    pv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_perf_projects(db, pv_id, limit=limit, offset=offset)


@router.get(
    "/performances/{pv_id}/related-performances",
    response_model=Paginated[PerformanceSummary],
    dependencies=_cache,
)
async def performance_related(
    pv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_perf_related_performances(db, pv_id, limit=limit, offset=offset)


@router.get(
    "/performances/{pv_id}/music-videos",
    response_model=Paginated[MusicVideoSummary],
    dependencies=_cache,
)
async def performance_music_videos(
    pv_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_perf_music_videos(db, pv_id, limit=limit, offset=offset)
