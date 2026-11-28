"""Staff review of heavy video contributors (audit D9).

A user who passes YT_RESOLVE_SOFT_LIMIT new YouTube lookups in a day lands in Pending, and
stops at YT_RESOLVE_HARD_LIMIT. Approving makes them a trusted contributor
(YT_RESOLVE_TRUSTED_LIMIT a day, until revoked).
"""
from __future__ import annotations

from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import _get_user, _user_row
from app.api.auth import require_staff
from app.core.database import get_db
from app.models.media import MusicVideo, PerformanceVideo
from app.models.social import ContributorReview
from app.models.user import User
from app.schemas.admin import (
    AdminContributedVideo,
    AdminContributedVideoListResponse,
    AdminContributorListResponse,
    AdminContributorResponse,
)
from app.services import moderation, youtube_budget
from app.workers.notification_tasks import enqueue_push

router = APIRouter(tags=["admin"])


def _matches(q: str | None) -> list:
    """Same search as /admin/users: start of username or email, or exact id."""
    if not q:
        return []
    prefix = f"{q.lower()}%"
    conds = [func.lower(User.username).like(prefix), func.lower(User.email).like(prefix)]
    if q.isdigit():
        conds.append(User.id == int(q))
    return [or_(*conds)]


def _today_start() -> datetime:
    day = youtube_budget.quota_day()
    return datetime.combine(day, time.min, tzinfo=youtube_budget.PACIFIC).astimezone(timezone.utc)


async def _video_counts(db: AsyncSession, user_ids: list[int]) -> tuple[dict[int, int], dict[int, int]]:
    if not user_ids:
        return {}, {}
    since = _today_start()
    total: dict[int, int] = {}
    today: dict[int, int] = {}
    for model in (MusicVideo, PerformanceVideo):
        rows = await db.execute(
            select(model.added_by_id, func.count(), func.count().filter(model.created_at >= since))
            .where(model.added_by_id.in_(user_ids)).group_by(model.added_by_id)
        )
        for uid, n_all, n_today in rows.all():
            total[uid] = total.get(uid, 0) + n_all
            today[uid] = today.get(uid, 0) + n_today
    return total, today


async def _rows(db: AsyncSession, users: list[User], reviews: dict[int, ContributorReview]) -> list[AdminContributorResponse]:
    ids = [u.id for u in users]
    resolves = await youtube_budget.resolves_today(ids)
    total, today = await _video_counts(db, ids)
    names = await moderation.usernames(
        db, {u.suspended_by_id for u in users} | {u.comped_by_id for u in users}
        | {u.trusted_contributor_by_id for u in users}
    )
    out = []
    for u in users:
        review = reviews.get(u.id)
        out.append(AdminContributorResponse(
            user=_user_row(u, names),
            resolves_today=resolves.get(u.id, 0),
            limit_today=youtube_budget.user_cap(u),
            videos_today=today.get(u.id, 0),
            videos_total=total.get(u.id, 0),
            flagged_at=review.created_at if review else None,
            review_decision=review.decision if review else None,
            trusted_at=u.trusted_contributor_at,
            trusted_by_username=names.get(u.trusted_contributor_by_id),
        ))
    return out


async def _todays_reviews(db: AsyncSession, user_ids: list[int]) -> dict[int, ContributorReview]:
    if not user_ids:
        return {}
    rows = await db.scalars(select(ContributorReview).where(
        ContributorReview.user_id.in_(user_ids), ContributorReview.day == youtube_budget.quota_day(),
    ))
    return {r.user_id: r for r in rows}


@router.get("/admin/contributors/pending", response_model=AdminContributorListResponse)
async def pending_contributors(
    q: str | None = Query(None, min_length=1, max_length=100),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Passed today's soft limit, not yet decided, not already trusted. Newest flag first."""
    where = [
        ContributorReview.day == youtube_budget.quota_day(),
        ContributorReview.decision.is_(None),
        User.trusted_contributor_at.is_(None),
        *_matches(q),
    ]
    base = select(ContributorReview, User).join(User, User.id == ContributorReview.user_id).where(*where)
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    pairs = (await db.execute(
        base.order_by(ContributorReview.created_at.desc()).limit(limit).offset(offset)
    )).all()
    items = await _rows(db, [u for _, u in pairs], {r.user_id: r for r, _ in pairs})
    return AdminContributorListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/admin/contributors/trusted", response_model=AdminContributorListResponse)
async def trusted_contributors(
    q: str | None = Query(None, min_length=1, max_length=100),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Everyone approved past the hard limit, most recently approved first."""
    where = [User.trusted_contributor_at.is_not(None), *_matches(q)]
    total = await db.scalar(select(func.count()).select_from(User).where(*where)) or 0
    users = list((await db.scalars(
        select(User).where(*where).order_by(User.trusted_contributor_at.desc()).limit(limit).offset(offset)
    )).all())
    items = await _rows(db, users, await _todays_reviews(db, [u.id for u in users]))
    return AdminContributorListResponse(items=items, total=total, limit=limit, offset=offset)


async def _one(db: AsyncSession, user: User) -> AdminContributorResponse:
    return (await _rows(db, [user], await _todays_reviews(db, [user.id])))[0]


@router.post("/admin/contributors/{user_id}/approve", response_model=AdminContributorResponse)
async def approve_contributor(
    user_id: int, staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    user = await _get_user(user_id, db)
    now = datetime.now(timezone.utc)
    if user.trusted_contributor_at is None:
        user.trusted_contributor_at = now
        user.trusted_contributor_by_id = staff.id
    review = (await _todays_reviews(db, [user.id])).get(user.id)
    if review is not None and review.decision is None:
        review.decision, review.decided_at, review.decided_by_id = "approved", now, staff.id
    moderation.log_action(db, staff.id, "contributor.approve", "users", user.id)
    await db.commit()
    enqueue_push(user.id, "You can keep adding videos",
                 "Thanks for all the videos! Your daily limit has been raised.", {"type": "contributor_approved"})
    return await _one(db, user)


@router.post("/admin/contributors/{user_id}/dismiss", response_model=AdminContributorResponse)
async def dismiss_contributor(
    user_id: int, staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    """Not approved: they stay at the normal limit and the row leaves Pending."""
    user = await _get_user(user_id, db)
    review = (await _todays_reviews(db, [user.id])).get(user.id)
    if review is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing pending for this user today.")
    if review.decision is None:
        review.decision = "dismissed"
        review.decided_at = datetime.now(timezone.utc)
        review.decided_by_id = staff.id
        moderation.log_action(db, staff.id, "contributor.dismiss", "users", user.id)
        await db.commit()
    return await _one(db, user)


@router.delete("/admin/contributors/{user_id}/trusted", response_model=AdminContributorResponse)
async def revoke_contributor(
    user_id: int, staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    user = await _get_user(user_id, db)
    if user.trusted_contributor_at is not None:
        user.trusted_contributor_at = None
        user.trusted_contributor_by_id = None
        moderation.log_action(db, staff.id, "contributor.revoke", "users", user.id)
        await db.commit()
    return await _one(db, user)


@router.get("/admin/contributors/{user_id}/videos", response_model=AdminContributedVideoListResponse)
async def contributed_videos(
    user_id: int,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """What they added, newest first, so staff can judge it before approving."""
    def part(model, kind):
        return select(
            literal(kind).label("content_type"), model.id, model.title, model.youtube_id,
            model.thumbnail, model.created_at,
        ).where(model.added_by_id == user_id)
    both = union_all(part(MusicVideo, "music_videos"), part(PerformanceVideo, "performance_videos")).subquery()
    total = await db.scalar(select(func.count()).select_from(both)) or 0
    rows = (await db.execute(
        select(both).order_by(both.c.created_at.desc().nulls_last(), both.c.id.desc()).limit(limit).offset(offset)
    )).all()
    return AdminContributedVideoListResponse(
        items=[AdminContributedVideo(**r._mapping) for r in rows], total=total, limit=limit, offset=offset,
    )
