"""Per-user state for a catalog entity, kept out of the cacheable detail endpoints so
those stay anonymous/CDN-cacheable. This one is authed and never cached."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.cache import cache_private
from app.core.database import get_db
from app.models.social import Review
from app.models.user import User
from app.schemas.detail import ReviewStateResponse

router = APIRouter(tags=["interactions"])

# content_type is the target table name, matching Review.content_type
_REVIEWABLE = {"projects", "songs", "music_videos", "performance_videos", "events", "covers"}


@router.get(
    "/me/review-state",
    response_model=ReviewStateResponse,
    dependencies=[Depends(cache_private)],
)
async def review_state(
    content_type: str = Query(..., description="target table, e.g. projects"),
    object_id: int = Query(..., ge=1),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Whether the current user has already reviewed this entity (and which review)."""
    if content_type not in _REVIEWABLE:
        return ReviewStateResponse(has_reviewed=False)
    review = await db.scalar(
        select(Review).where(
            Review.user_id == current_user.id,
            Review.content_type == content_type,
            Review.object_id == object_id,
            Review.is_latest.is_(True),
        )
    )
    if review is None:
        return ReviewStateResponse(has_reviewed=False)
    return ReviewStateResponse(
        has_reviewed=True,
        review_id=review.id,
        stars=float(review.stars) if review.stars is not None else None,
    )
