from pydantic import BaseModel, Field

from app.models.event import EventType


# Lengths match the columns: longer input used to reach Postgres and come back as a 500.
class EventSeriesCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    series_type: EventType = EventType.OTHER
    description: str = Field(default="", max_length=5000)


class EventCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    date: str | None = Field(default=None, max_length=10)
    event_type: EventType = EventType.OTHER
    location: str | None = Field(default=None, max_length=255)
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
