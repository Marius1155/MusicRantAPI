"""Public, CDN-cacheable song detail view + the videos a song turns up in."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache_detail
from app.core.database import get_db
from app.schemas.common import (
    MusicVideoSummary,
    Paginated,
    PerformanceSummary,
    SongSummary,
)
from app.schemas.detail import SongDetailResponse
from app.services.catalog import songs as svc

router = APIRouter(tags=["songs"], dependencies=[Depends(cache_detail())])

_Limit = Query(20, ge=1, le=100)
_Offset = Query(0, ge=0, le=5000)


@router.get("/songs/{song_id}", response_model=SongDetailResponse)
async def song_detail(song_id: int, db: AsyncSession = Depends(get_db)):
    song = await svc.get_song_detail(db, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found.")
    return song


@router.get("/songs/{song_id}/versions", response_model=Paginated[SongSummary])
async def song_versions(
    song_id: int,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    """Other recordings of the same work: live takes, edits, remixes and covers.

    Empty for a song with no known work, and for one whose work has no other recordings.
    The song page embeds the first few, so this is only needed for "see all".
    """
    return await svc.list_song_versions(db, song_id, limit=limit, offset=offset)


@router.get("/songs/{song_id}/music-videos", response_model=Paginated[MusicVideoSummary])
async def song_music_videos(
    song_id: int,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_song_music_videos(db, song_id, limit=limit, offset=offset)


@router.get("/songs/{song_id}/performances", response_model=Paginated[PerformanceSummary])
async def song_performances(
    song_id: int,
    limit: int = _Limit,
    offset: int = _Offset,
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_song_performances(db, song_id, limit=limit, offset=offset)
