"""Admin curation of the browse "featured" rail. Staff toggle is_featured (+ an optional
short message) on any reviewable catalog type or an artist. The browse page reads these,
ordered by popularity_score."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_staff
from app.core.database import get_db
from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.models.user import User

router = APIRouter(tags=["admin"])

# content_type -> model for the featurable entities (reviewable catalog types + artists).
FEATURABLE = {
    "projects": Project,
    "songs": Song,
    "music_videos": MusicVideo,
    "performance_videos": PerformanceVideo,
    "events": Event,
    "event_series": EventSeries,
    "artists": Artist,
}


class SetFeaturedRequest(BaseModel):
    is_featured: bool
    featured_message: str = Field(default="", max_length=280)


class FeaturedResponse(BaseModel):
    content_type: str
    object_id: int
    is_featured: bool
    featured_message: str


@router.put("/admin/featured/{content_type}/{object_id}", response_model=FeaturedResponse)
async def set_featured(
    content_type: str,
    object_id: int,
    body: SetFeaturedRequest,
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    model = FEATURABLE.get(content_type)
    if model is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"content_type must be one of {sorted(FEATURABLE)}")
    obj = await db.get(model, object_id)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    obj.is_featured = body.is_featured
    obj.featured_message = body.featured_message if body.is_featured else ""
    await db.commit()
    return FeaturedResponse(
        content_type=content_type, object_id=object_id,
        is_featured=obj.is_featured, featured_message=obj.featured_message,
    )
