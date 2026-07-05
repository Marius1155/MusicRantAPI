"""Personalized feed endpoint. Serves a ranked page of posts/reviews; the ranking +
candidate collection live in app.services.feed."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.api.reviews import build_review_response
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.models.user import User
from app.schemas.feed import FeedResponse, FollowingFeedResponse
from app.schemas.review import LikedBy
from app.services import feed as feed_service

router = APIRouter(tags=["feed"])


@router.get("/feed", response_model=FeedResponse,
            dependencies=[Depends(rate_limit(60, 60, "feed"))])
async def get_feed(
    cursor: int = Query(0, ge=0, description="offset from a previous next_cursor; 0 starts a page"),
    refresh: bool = Query(False, description="rebuild the feed from scratch (pull-to-refresh)"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows, next_cursor, version, sources = await feed_service.serve(db, current_user.id, cursor, refresh)
    nl_ids = [r.id for r in rows if sources.get(r.id) == feed_service.NETWORK_LIKES]
    likers = await feed_service.network_likers(db, current_user.id, nl_ids)
    items = []
    for r in rows:
        lb = likers.get(r.id)
        liked_by = LikedBy(id=lb[0].id, username=lb[0].username, display_name=lb[0].display_name,
                           others_count=lb[1]) if lb is not None else None
        items.append(await build_review_response(db, r, current_user, liked_by=liked_by))
    return FeedResponse(items=items, next_cursor=next_cursor, version=version)


@router.get("/feed/following", response_model=FollowingFeedResponse,
            dependencies=[Depends(rate_limit(60, 60, "feedfollowing"))])
async def get_following_feed(
    cursor: int | None = Query(None, ge=1, description="id of the last item from the previous page; omit to start"),
    limit: int = Query(20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Reverse-chronological timeline of top-level posts/reviews from people you follow."""
    rows = await feed_service.following_feed(db, current_user.id, cursor=cursor, limit=limit)
    items = [await build_review_response(db, r, current_user) for r in rows]
    next_cursor = rows[-1].id if len(rows) == limit else None
    return FollowingFeedResponse(items=items, next_cursor=next_cursor)
