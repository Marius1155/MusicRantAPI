"""Events & event series: subscribers create them (also created inline during performance
import); admins attach the picture afterward via a presigned S3 upload.
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_premium, require_staff
from app.core.cache import cache_detail
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations import s3_media
from app.services import media_uploads
from app.models.event import Event, EventSeries
from app.models.user import User
from app.schemas.event import (
    EventCreateRequest,
    EventResponse,
    EventSeriesCreateRequest,
    EventSeriesResponse,
)
from app.schemas.common import (
    ArtistSummary,
    EventSummary,
    EventSeriesSummary,
    Paginated,
    PerformanceSummary,
    SongSummary,
)
from app.schemas.detail import EventDetailResponse, EventSeriesDetailResponse
from app.schemas.profile import ConfirmImageRequest, ImageUploadRequest, ImageUploadTicket
from app.services.catalog import events as detail_svc
from app.services.events import create_event, create_event_series
from app.workers import search_tasks

router = APIRouter(tags=["events"])

_cache = [Depends(cache_detail())]


# Create (subscribers)

# New catalog rows go live unreviewed, so creation is paced per user.
_create_limit = [Depends(rate_limit(30, 3600, "eventcreate"))]


@router.post("/event-series", response_model=EventSeriesResponse, status_code=status.HTTP_201_CREATED,
             dependencies=_create_limit)
async def create_series(
    data: EventSeriesCreateRequest,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    series = await create_event_series(db, data, current_user.id)
    await db.commit()
    await db.refresh(series)
    search_tasks.enqueue_catalog_row_sync("event_series", series.id)
    return series


@router.post("/events", response_model=EventResponse, status_code=status.HTTP_201_CREATED,
             dependencies=_create_limit)
async def create_new_event(
    data: EventCreateRequest,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    event = await create_event(db, data, current_user.id)
    await db.commit()
    await db.refresh(event)
    search_tasks.enqueue_catalog_row_sync("events", event.id)
    return event


# Admin picture upload (signed Cloudinary, 12 colors, auto-confirmed)

async def _upload_url(user_id: int, body: ImageUploadRequest) -> ImageUploadTicket:
    ticket = await media_uploads.presign(user_id, body.content_type, body.size)
    return ImageUploadTicket(**asdict(ticket))


async def _confirm_image(kind: str, entity, user_id: int, token: str, db: AsyncSession):
    from app.utils.colors import COLOR_FIELDS

    confirmed = await media_uploads.confirm(
        role="event",
        prefix=s3_media.event_prefix(kind, entity.id),
        user_id=user_id,
        token=token,
        current_url=entity.picture,
    )
    entity.picture = confirmed.url
    entity.picture_is_confirmed = True
    for field in COLOR_FIELDS:
        setattr(entity, field, confirmed.colors[field])
    await db.commit()
    await db.refresh(entity)
    return entity


async def _get_event(event_id: int, db: AsyncSession) -> Event:
    event = await db.get(Event, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found.")
    return event


async def _get_series(series_id: int, db: AsyncSession) -> EventSeries:
    series = await db.get(EventSeries, series_id)
    if series is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event series not found.")
    return series


@router.post(
    "/admin/events/{event_id}/image/upload-url",
    response_model=ImageUploadTicket,
    dependencies=[Depends(rate_limit(20, 300, "eventimg"))],
)
async def event_image_upload_url(
    event_id: int, body: ImageUploadRequest,
    staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    await _get_event(event_id, db)
    return await _upload_url(staff.id, body)


@router.put("/admin/events/{event_id}/image", response_model=EventResponse)
async def confirm_event_image(
    event_id: int, body: ConfirmImageRequest,
    staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    return await _confirm_image("event", await _get_event(event_id, db), staff.id, body.media_token, db)


@router.post(
    "/admin/event-series/{series_id}/image/upload-url",
    response_model=ImageUploadTicket,
    dependencies=[Depends(rate_limit(20, 300, "eventimg"))],
)
async def series_image_upload_url(
    series_id: int, body: ImageUploadRequest,
    staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    await _get_series(series_id, db)
    return await _upload_url(staff.id, body)


@router.put("/admin/event-series/{series_id}/image", response_model=EventSeriesResponse)
async def confirm_series_image(
    series_id: int, body: ConfirmImageRequest,
    staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db)
):
    return await _confirm_image("series", await _get_series(series_id, db), staff.id, body.media_token, db)


# Public detail views + lists (CDN-cacheable)

@router.get("/events", response_model=Paginated[EventSummary], dependencies=_cache)
async def popular_events(
    exclude: int | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Most popular events overall (the 'other popular events' rail)."""
    return await detail_svc.list_popular_events(db, exclude=exclude, limit=limit, offset=offset)


@router.get("/events/{event_id}", response_model=EventDetailResponse, dependencies=_cache)
async def event_detail(event_id: int, db: AsyncSession = Depends(get_db)):
    event = await detail_svc.get_event_detail(db, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found.")
    return event


@router.get("/events/{event_id}/songs", response_model=Paginated[SongSummary], dependencies=_cache)
async def event_songs(
    event_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_event_songs(db, event_id, limit=limit, offset=offset)


@router.get("/events/{event_id}/artists", response_model=Paginated[ArtistSummary], dependencies=_cache)
async def event_artists(
    event_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_event_artists(db, event_id, limit=limit, offset=offset)


@router.get(
    "/events/{event_id}/performances",
    response_model=Paginated[PerformanceSummary],
    dependencies=_cache,
)
async def event_performances(
    event_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_event_performances(db, event_id, limit=limit, offset=offset)


@router.get("/event-series", response_model=Paginated[EventSeriesSummary], dependencies=_cache)
async def popular_event_series(
    exclude: int | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Most popular event series overall (ranked by star average)."""
    return await detail_svc.list_popular_event_series(db, exclude=exclude, limit=limit, offset=offset)


@router.get(
    "/event-series/{series_id}", response_model=EventSeriesDetailResponse, dependencies=_cache
)
async def event_series_detail(series_id: int, db: AsyncSession = Depends(get_db)):
    series = await detail_svc.get_event_series_detail(db, series_id)
    if series is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event series not found.")
    return series


@router.get(
    "/event-series/{series_id}/events",
    response_model=Paginated[EventSummary],
    dependencies=_cache,
)
async def event_series_events(
    series_id: int,
    exclude: int | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_series_events(
        db, series_id, exclude=exclude, limit=limit, offset=offset
    )


@router.get(
    "/event-series/{series_id}/performances",
    response_model=Paginated[PerformanceSummary],
    dependencies=_cache,
)
async def event_series_performances(
    series_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),
):
    return await detail_svc.list_series_performances(db, series_id, limit=limit, offset=offset)
