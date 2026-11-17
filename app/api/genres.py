"""Public, CDN-cacheable genre page: the genre plus its most popular work."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache_public
from app.core.database import get_db
from app.schemas.common import ArtistSummary, Paginated, ProjectSummary, SongSummary
from app.schemas.detail import GenreDetailResponse
from app.services.catalog import genres as svc

router = APIRouter(tags=["genres"], dependencies=[Depends(cache_public())])

_Limit = Query(20, ge=1, le=100)
_Offset = Query(0, ge=0, le=5000)


@router.get("/genres/{genre_id}", response_model=GenreDetailResponse)
async def genre_detail(genre_id: int, db: AsyncSession = Depends(get_db)):
    genre = await svc.get_genre_detail(db, genre_id)
    if genre is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Genre not found.")
    return genre


@router.get("/genres/{genre_id}/projects", response_model=Paginated[ProjectSummary])
async def genre_projects(
    genre_id: int, limit: int = _Limit, offset: int = _Offset, db: AsyncSession = Depends(get_db)
):
    return await svc.list_genre_projects(db, genre_id, limit=limit, offset=offset)


@router.get("/genres/{genre_id}/songs", response_model=Paginated[SongSummary])
async def genre_songs(
    genre_id: int, limit: int = _Limit, offset: int = _Offset, db: AsyncSession = Depends(get_db)
):
    return await svc.list_genre_songs(db, genre_id, limit=limit, offset=offset)


@router.get("/genres/{genre_id}/artists", response_model=Paginated[ArtistSummary])
async def genre_artists(
    genre_id: int, limit: int = _Limit, offset: int = _Offset, db: AsyncSession = Depends(get_db)
):
    return await svc.list_genre_artists(db, genre_id, limit=limit, offset=offset)
