from pydantic import BaseModel

from app.models.event import EventType


class EventSeriesCreateRequest(BaseModel):
    name: str
    series_type: EventType = EventType.OTHER
    description: str = ""


class EventCreateRequest(BaseModel):
    name: str
    date: str | None = None
    event_type: EventType = EventType.OTHER
    location: str | None = None
    series_id: int | None = None   # attach to a series (else it's a one-time event)


class EventSeriesResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    name: str
    series_type: EventType
    description: str
    picture: str | None
    picture_is_confirmed: bool


class EventResponse(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    name: str
    event_type: EventType
    date: str | None
    location: str | None
    is_one_time: bool
    series_id: int | None
    picture: str | None
    picture_is_confirmed: bool
