"""Event / event-series creation, shared by the performance import and the standalone
event endpoints. Callers own the transaction; these helpers flush so ids are available.
"""
from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.event import Event, EventSeries, EventType
from app.models.mixins import build_search_text
from app.schemas.event import EventCreateRequest, EventSeriesCreateRequest


async def create_event_series(
    db: AsyncSession, data: EventSeriesCreateRequest, user_id: int
) -> EventSeries:
    series = EventSeries(
        name=data.name,
        series_type=data.series_type,
        description=data.description,
        search_text=build_search_text(data.name),
        added_by_id=user_id,
    )
    db.add(series)
    await db.flush()
    return series


async def create_event(db: AsyncSession, data: EventCreateRequest, user_id: int) -> Event:
    if data.series_id is not None and await db.get(EventSeries, data.series_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event series not found.")
    event = Event(
        name=data.name,
        event_type=data.event_type,
        date=data.date,
        location=data.location,
        series_id=data.series_id,
        is_one_time=data.series_id is None,
        search_text=build_search_text(data.name),
        added_by_id=user_id,
    )
    db.add(event)
    await db.flush()
    return event


async def resolve_or_create_event(
    db: AsyncSession,
    *,
    event_id: int | None,
    event_name: str | None,
    event_date: str | None,
    event_type: EventType | None,
    event_location: str | None,
    event_series_id: int | None,
    event_series_name: str | None,
    user_id: int,
) -> Event | None:
    """For the performance import: use an existing event, create one (optionally under a
    series), or return None for a standalone performance."""
    if event_id is not None:
        event = await db.get(Event, event_id)
        if event is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found.")
        return event
    if not event_name:
        return None

    series: EventSeries | None = None
    is_one_time = True
    etype = event_type or EventType.OTHER
    if event_series_id is not None:
        series = await db.get(EventSeries, event_series_id)
        if series is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event series not found.")
        is_one_time, etype = False, series.series_type
    elif event_series_name:
        series = await create_event_series(
            db, EventSeriesCreateRequest(name=event_series_name, series_type=etype), user_id
        )
        is_one_time = False

    event = Event(
        name=event_name,
        event_type=etype,
        date=event_date,
        location=event_location,
        series_id=series.id if series else None,
        is_one_time=is_one_time,
        search_text=build_search_text(event_name),
        added_by_id=user_id,
    )
    db.add(event)
    await db.flush()
    return event
