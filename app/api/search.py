"""Search endpoints.

Three for the search view (blended music, reviews/posts, users) and four single-type
pickers used while adding music videos / performances / events. All read-only, public, and
CDN-cacheable; ranking + indexing live in app.search.fts. Pages use has_more, not a total.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.reviews import build_review_responses
from app.api.auth import get_current_user_optional
from app.core.cache import cache_private, cache_public
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.models.user import User
from app.schemas.common import (
    ArtistSummary, EventSeriesSummary, EventSummary, MusicVideoSummary, PerformanceSummary,
    ProjectSummary, SongSummary,
)
from app.schemas.review import ReviewResponse
from app.schemas.search import MusicSearchItem, SearchPage, UserSearchResult
from app.search import fts
from app.search.meili import MeiliError
from app.services import search as search_svc
from app.services.catalog import builders
from app.services.relationships import hidden_user_ids

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])

# 90/min: the catalog searches are sent without a token (so the edge can cache them), which
# keys this on the IP, and a carrier NAT shares one IP between many people typing at once.
_cache = [Depends(cache_public()), Depends(rate_limit(90, 60, "search"))]
# people and posts leave out whoever the viewer blocked/muted (or was blocked by), so per-user
_per_user = [Depends(cache_private), Depends(rate_limit(30, 60, "search"))]


def _page(items: list, limit: int, offset: int, has_more: bool) -> SearchPage:
    return SearchPage(items=items, limit=limit, offset=offset, has_more=has_more)


def _unavailable(exc: MeiliError) -> HTTPException:
    """Search is down. Deliberately NOT a fallback to Postgres FTS: that path is the >30s
    query this replaced, so falling back under load would turn a search outage into a
    database outage."""
    logger.warning("search unavailable: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Search is temporarily unavailable. Please try again shortly.",
    )


def _q(q: str = Query(min_length=1, max_length=200, description="Search query")) -> str:
    return q


def _limit(limit: int = Query(20, ge=1, le=50)) -> int:
    return limit


def _offset(offset: int = Query(0, ge=0, le=1000)) -> int:
    return offset


@router.get("/music", response_model=SearchPage[MusicSearchItem], dependencies=_cache)
async def search_music(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Blended catalog search: songs, projects, artists, music videos, performances, events
    and event series interleaved, most relevant first."""
    try:
        items, has_more = await search_svc.music_search(db, q, limit=limit, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    return _page(items, limit, offset, has_more)


@router.get("/reviews", response_model=SearchPage[ReviewResponse], dependencies=_per_user)
async def search_reviews(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Posts and reviews by their text, author name, sub-rating topics/notes, and (for a
    review) the reviewed object's title + artists."""
    try:
        rows = await fts.search_posts(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    hidden = await hidden_user_ids(db, viewer.id if viewer else None)
    items = await build_review_responses(db, [r for r in rows[:limit] if r.user_id not in hidden], viewer)
    return _page(items, limit, offset, has_more)


@router.get("/users", response_model=SearchPage[UserSearchResult], dependencies=_per_user)
async def search_users(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    viewer: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Users by username and display name."""
    try:
        rows = await fts.search_users(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    hidden = await hidden_user_ids(db, viewer.id if viewer else None)
    items = [UserSearchResult.model_validate(u) for u in rows[:limit] if u.id not in hidden]
    return _page(items, limit, offset, has_more)


# Single-type pickers (music video / performance / event creation flows)

@router.get("/songs", response_model=SearchPage[SongSummary], dependencies=_cache)
async def search_songs(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Songs by title + artist names (picking songs for a music video / performance)."""
    try:
        rows = await fts.search_songs(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    items = await builders.song_summaries(db, rows[:limit])
    return _page(items, limit, offset, has_more)


@router.get("/projects", response_model=SearchPage[ProjectSummary], dependencies=_cache)
async def search_projects(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Albums, EPs and singles by title + artist names (picking profile favourites)."""
    try:
        rows = await fts.search_albums(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    items = await builders.project_summaries(db, rows[:limit], enrich=False)
    return _page(items, limit, offset, has_more)


@router.get("/music-videos", response_model=SearchPage[MusicVideoSummary], dependencies=_cache)
async def search_music_videos(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Music videos by title (picking profile favourites)."""
    try:
        rows = await fts.search_music_videos(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    return _page(builders.music_video_summaries(rows[:limit]), limit, offset, has_more)


@router.get("/performances", response_model=SearchPage[PerformanceSummary], dependencies=_cache)
async def search_performances(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Performances by title (picking profile favourites)."""
    try:
        rows = await fts.search_performances(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    return _page(builders.performance_summaries(rows[:limit]), limit, offset, has_more)


@router.get("/artists", response_model=SearchPage[ArtistSummary], dependencies=_cache)
async def search_artists(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Artists by name (picking performers for a performance)."""
    try:
        rows = await fts.search_artists(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    items = builders.artist_summaries(rows[:limit])
    return _page(items, limit, offset, has_more)


@router.get("/events", response_model=SearchPage[EventSummary], dependencies=_cache)
async def search_events(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Events by name (checking whether an event already exists before creating one)."""
    try:
        rows = await fts.search_events(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    items = builders.event_summaries(rows[:limit])
    return _page(items, limit, offset, has_more)


@router.get("/event-series", response_model=SearchPage[EventSeriesSummary], dependencies=_cache)
async def search_event_series(
    q: str = Depends(_q),
    limit: int = Depends(_limit),
    offset: int = Depends(_offset),
    db: AsyncSession = Depends(get_db),
):
    """Event series by name (checking whether a series already exists before creating one)."""
    try:
        rows = await fts.search_event_series(db, q, limit=limit + 1, offset=offset)
    except MeiliError as exc:
        raise _unavailable(exc)
    has_more = len(rows) > limit
    items = builders.event_series_summaries(rows[:limit])
    return _page(items, limit, offset, has_more)
