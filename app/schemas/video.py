from pydantic import BaseModel

from app.models.event import EventType


class YoutubeResolveRequest(BaseModel):
    url: str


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
    youtube_id: str
    youtube_url: str
    title: str               # single song: the song's title; multi-song: user-edited
    release_date: str
    duration_ms: int
    song_ids: list[int]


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
    youtube_id: str
    youtube_url: str
    release_date: str
    duration_ms: int
    song_ids: list[int]
    artist_ids: list[int]    # the performers (may differ from the songs' artists)
    # Event: attach to an existing one (event_id) or create one (event_name + optionally a
    # series via event_series_id or event_series_name). Omit all for a standalone performance.
    event_id: int | None = None
    event_name: str | None = None
    event_date: str | None = None
    event_type: EventType | None = None
    event_location: str | None = None
    event_series_id: int | None = None
    event_series_name: str | None = None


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
