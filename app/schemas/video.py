from typing import Annotated

from pydantic import BaseModel, Field

from app.models.event import EventType

# These come back from the client on create, so they are checked like any other input: the
# id goes into URLs we store and fetch, and the rest into fixed-width columns.
YoutubeId = Annotated[str, Field(pattern=r"^[0-9A-Za-z_-]{11}$")]
IsoDate = Annotated[str, Field(pattern=r"^(\d{4}-\d{2}-\d{2})?$")]
DurationMs = Annotated[int, Field(ge=0, le=24 * 3600 * 1000)]
IdList = Annotated[list[Annotated[int, Field(ge=1)]], Field(max_length=50)]


class YoutubeResolveRequest(BaseModel):
    url: str = Field(max_length=500)


class YoutubeResolveResponse(BaseModel):
    """Import-preview metadata. The client edits the title and posts the rest back."""
    youtube_id: str
    youtube_url: str
    title: str
    channel_name: str       # shown only so the user confirms the right video; not stored
    release_date: str
    duration_ms: int
    thumbnail_url: str
    view_count: int | None = None      # preview only; not stored
    existing_type: str | None = None   # "music_video" | "performance" if already imported
    existing_id: int | None = None


class _VideoColors(BaseModel):
    primary_color_light: str
    primary_color_dark: str
    secondary_color_light: str
    secondary_color_dark: str
    primary_color_light_text: str
    primary_color_light_star: str
    primary_color_dark_text: str
    primary_color_dark_star: str
    secondary_color_light_text: str
    secondary_color_light_star: str
    secondary_color_dark_text: str
    secondary_color_dark_star: str


class MusicVideoCreateRequest(BaseModel):
    youtube_id: YoutubeId
    youtube_url: str = Field(max_length=500)
    title: str = Field(min_length=1, max_length=500)  # single song: its title; multi-song: user-edited
    release_date: IsoDate
    duration_ms: DurationMs
    song_ids: IdList


class MusicVideoResponse(_VideoColors):
    model_config = {"from_attributes": True}
    id: int
    youtube_id: str | None
    youtube: str
    title: str
    release_date: str
    length: int
    number_of_songs: int
    thumbnail: str | None


class PerformanceCreateRequest(BaseModel):
    youtube_id: YoutubeId
    youtube_url: str = Field(max_length=500)
    release_date: IsoDate
    duration_ms: DurationMs
    song_ids: IdList
    artist_ids: IdList       # the performers (may differ from the songs' artists)
    # Event: attach to an existing one (event_id) or create one (event_name + optionally a
    # series via event_series_id or event_series_name). Omit all for a standalone performance.
    event_id: int | None = None
    event_name: str | None = Field(default=None, max_length=255)
    event_date: str | None = Field(default=None, max_length=10)
    event_type: EventType | None = None
    event_location: str | None = Field(default=None, max_length=255)
    event_series_id: int | None = None
    event_series_name: str | None = Field(default=None, max_length=255)


class PerformanceResponse(_VideoColors):
    model_config = {"from_attributes": True}
    id: int
    youtube_id: str | None
    youtube: str
    title: str
    release_date: str
    length: int
    number_of_songs: int
    thumbnail: str | None
    event_id: int | None
