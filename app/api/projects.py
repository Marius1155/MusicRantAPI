"""Public, CDN-cacheable project detail view + its related lists."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache_detail
from app.core.database import get_db
from app.schemas.common import MusicVideoSummary, Paginated, PerformanceSummary
from app.schemas.detail import ProjectDetailResponse
from app.services.catalog import projects as svc

router = APIRouter(tags=["projects"], dependencies=[Depends(cache_detail())])


@router.get("/projects/{project_id}", response_model=ProjectDetailResponse)
async def project_detail(project_id: int, db: AsyncSession = Depends(get_db)):
    project = await svc.get_project_detail(db, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    return project


@router.get("/projects/{project_id}/music-videos", response_model=Paginated[MusicVideoSummary])
async def project_music_videos(
    project_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_project_music_videos(db, project_id, limit=limit, offset=offset)


@router.get("/projects/{project_id}/performances", response_model=Paginated[PerformanceSummary])
async def project_performances(
    project_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_project_performances(db, project_id, limit=limit, offset=offset)
