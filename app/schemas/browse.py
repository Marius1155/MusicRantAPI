from pydantic import BaseModel

from app.schemas.common import (
    ArtistSummary,
    EventSeriesSummary,
    EventSummary,
    MusicVideoSummary,
    PerformanceSummary,
    ProjectSummary,
    SongSummary,
)
from app.schemas.review import ReviewResponse


class BrowseEntry(BaseModel):
    """One catalog card on the browse page; content_type says which payload is set."""
    content_type: str
    featured_message: str | None = None  # only on the featured rail
    song: SongSummary | None = None
    project: ProjectSummary | None = None
    artist: ArtistSummary | None = None
    music_video: MusicVideoSummary | None = None
    performance: PerformanceSummary | None = None
    event: EventSummary | None = None
    event_series: EventSeriesSummary | None = None


class BrowseResponse(BaseModel):
    featured: list[BrowseEntry]   # mixed types, popularity-sorted
    popular: list[BrowseEntry]    # reviewable types, interleaved by type
    hot_posts: list[ReviewResponse]
