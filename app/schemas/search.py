"""Response shapes for the search endpoints.

Search pages use has_more (limit+1 probe) instead of a total: a COUNT over the FTS
predicate across millions of rows isn't worth it, and a search UI only needs "more?".
"""
from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

from app.models.user import SubscriptionTier
from app.schemas.common import (
    ArtistSummary,
    EventSeriesSummary,
    EventSummary,
    MusicVideoSummary,
    PerformanceSummary,
    ProjectSummary,
    SongSummary,
)

T = TypeVar("T")


class SearchPage(BaseModel, Generic[T]):
    items: list[T]
    limit: int
    offset: int
    has_more: bool


class MusicSearchItem(BaseModel):
    """One blended music result. `type` is the content_type; exactly one payload is set."""
    type: str
    song: SongSummary | None = None
    project: ProjectSummary | None = None
    artist: ArtistSummary | None = None
    music_video: MusicVideoSummary | None = None
    performance: PerformanceSummary | None = None
    event: EventSummary | None = None
    event_series: EventSeriesSummary | None = None


class UserSearchResult(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    username: str
    display_name: str | None
    profile_picture: str | None
    subscription_tier: SubscriptionTier = SubscriptionTier.FREE
    bio: str
    followers_count: int
