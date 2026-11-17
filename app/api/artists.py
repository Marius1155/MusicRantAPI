"""Public, CDN-cacheable artist detail view + catalog lists.

The list endpoints double as the "more by this artist" sections on project / music-video /
performance pages (call with sort=popular and exclude={current id})."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache_detail
from app.core.database import get_db
from app.schemas.common import (
    ArtistSummary,
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    ProjectSummary,
    SongSummary,
)
from app.schemas.detail import ArtistDetailResponse
from app.services.catalog import artists as svc

router = APIRouter(tags=["artists"], dependencies=[Depends(cache_detail())])

_Limit = Query(20, ge=1, le=100)
_Offset = Query(0, ge=0, le=5000)
_Sort = Query("recent", pattern="^(recent|popular)$")


@router.get("/artists/{artist_id}", response_model=ArtistDetailResponse)
async def artist_detail(artist_id: int, db: AsyncSession = Depends(get_db)):
    artist = await svc.get_artist_detail(db, artist_id)
    if artist is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artist not found.")
    return artist


@router.get("/artists/{artist_id}/projects", response_model=Paginated[ProjectSummary])
async def artist_projects(
    artist_id: int,
    kind: str = Query("all", pattern="^(album|compilation|single_ep|all)$"),
    sort: str = _Sort,
    exclude: int | None = None,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_artist_projects(
        db, artist_id, kind=kind, sort=sort, exclude=exclude, limit=limit, offset=offset
    )


@router.get("/artists/{artist_id}/songs", response_model=Paginated[SongSummary])
async def artist_songs(
    artist_id: int,
    sort: str = _Sort,
    exclude: int | None = None,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_artist_songs(
        db, artist_id, sort=sort, exclude=exclude, limit=limit, offset=offset
    )


@router.get("/artists/{artist_id}/music-videos", response_model=Paginated[MusicVideoSummary])
async def artist_music_videos(
    artist_id: int,
    sort: str = _Sort,
    exclude: int | None = None,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_artist_music_videos(
        db, artist_id, sort=sort, exclude=exclude, limit=limit, offset=offset
    )


@router.get("/artists/{artist_id}/performances", response_model=Paginated[PerformanceSummary])
async def artist_performances(
    artist_id: int,
    sort: str = _Sort,
    exclude: int | None = None,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_artist_performances(
        db, artist_id, sort=sort, exclude=exclude, limit=limit, offset=offset
    )


@router.get("/artists/{artist_id}/similar", response_model=Paginated[ArtistSummary])
async def artist_similar(
    artist_id: int,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_similar_artists(db, artist_id, limit=limit, offset=offset)
