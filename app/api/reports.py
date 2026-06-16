"""User reporting + admin moderation. Resolving acts on the whole target (all pending
reports for it flip together): resolving a reported post tombstones it; reported catalog
data is left for a manual fix. User suspension is a separate, deliberate admin action."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user, require_staff
from app.api.reviews import _take_down
from app.core import realtime
from app.core.database import get_db
from app.integrations.cloudinary_uploads import destroy_media
from app.core.ratelimit import rate_limit
from app.core.redis import revoke_all_refresh_tokens
from app.models.messaging import Message
from app.models.social import Report, ReportStatus, Review
from app.models.user import User
from app.schemas.report import ReportCreateRequest, ReportListResponse, ReportResponse
from app.services import ratings
from app.services import messaging as messaging_svc
from app.workers.rating_tasks import enqueue_artist_rating_recompute, enqueue_series_rating_recompute

router = APIRouter(tags=["reports"])

# reportable targets and which admin bucket they fall in
MODERATION_TYPES = {"reviews", "users", "messages"}
DATA_TYPES = set(ratings.ORDER_MODELS)  # the 8 catalog types
REPORT_MODELS = {**ratings.ORDER_MODELS, "reviews": Review, "users": User, "messages": Message}


@router.post("/reports", response_model=ReportResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit(20, 3600, "report"))])
async def create_report(
    body: ReportCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    model = REPORT_MODELS.get(body.content_type)
    if model is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That type can't be reported.")
    target = await db.get(model, body.object_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Reported object not found.")
    # you can only report a message in a conversation you're part of
    if body.content_type == "messages":
        if await messaging_svc.get_participant(db, target.conversation_id, current_user.id) is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't report this message.")

    # one open report per (reporter, target)
    existing = await db.scalar(
        select(Report).where(
            Report.user_id == current_user.id,
            Report.content_type == body.content_type,
            Report.object_id == body.object_id,
            Report.status == ReportStatus.PENDING,
        )
    )
    if existing is not None:
        return existing
    report = Report(user_id=current_user.id, content_type=body.content_type,
                    object_id=body.object_id, reason=body.reason)
    db.add(report)
    await db.commit()
    await db.refresh(report)
    return report


# Admin

@router.get("/admin/reports", response_model=ReportListResponse)
async def list_reports(
    category: str | None = Query(None, pattern="^(moderation|data)$"),
    status_filter: ReportStatus = Query(ReportStatus.PENDING, alias="status"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    where = [Report.status == status_filter]
    if category == "moderation":
        where.append(Report.content_type.in_(MODERATION_TYPES))
    elif category == "data":
        where.append(Report.content_type.in_(DATA_TYPES))
    total = await db.scalar(select(func.count()).select_from(Report).where(*where))
    rows = (await db.execute(
        select(Report).where(*where).order_by(Report.created_at).limit(limit).offset(offset)
    )).scalars().all()
    return ReportListResponse(items=list(rows), total=total or 0, limit=limit, offset=offset)


async def _settle(db: AsyncSession, report_id: int, new_status: ReportStatus, admin: User) -> Report:
    report = await db.get(Report, report_id)
    if report is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Report not found.")
    # settle every pending report for the same target at once
    await db.execute(
        update(Report).where(
            Report.content_type == report.content_type,
            Report.object_id == report.object_id,
            Report.status == ReportStatus.PENDING,
        ).values(status=new_status, resolved_by_id=admin.id, resolved_at=datetime.now(timezone.utc))
    )
    return report


@router.post("/admin/reports/{report_id}/resolve", response_model=ReportResponse)
async def resolve_report(
    report_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    """Resolve: a reported post/review is taken down; reported catalog data is left for a
    manual fix; reported users are just marked handled (suspension is a separate action)."""
    report = await _settle(db, report_id, ReportStatus.RESOLVED, _staff)
    artists, series = set(), set()
    taken_down_msg = None
    if report.content_type == "reviews":
        review = await db.get(Review, report.object_id)
        if review is not None and not review.is_deleted:
            artists, series = await _take_down(db, review)
    elif report.content_type == "messages":
        message = await db.get(Message, report.object_id)
        if message is not None and not message.is_deleted:
            to_destroy = await messaging_svc.delete_message(db, message)
            taken_down_msg = (message.conversation_id, message.id, to_destroy)
    await db.commit()
    enqueue_artist_rating_recompute(artists)
    enqueue_series_rating_recompute(series)
    if taken_down_msg is not None:
        conv_id, msg_id, to_destroy = taken_down_msg
        if to_destroy is not None:
            await destroy_media(*to_destroy)
        event = {"type": realtime.EV_MESSAGE_DELETED, "conversation_id": conv_id, "message_id": msg_id}
        for p in await messaging_svc.active_participants(db, conv_id):
            await realtime.publish(p.user_id, event)
    await db.refresh(report)
    return report


@router.post("/admin/reports/{report_id}/dismiss", response_model=ReportResponse)
async def dismiss_report(
    report_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    report = await _settle(db, report_id, ReportStatus.DISMISSED, _staff)
    await db.commit()
    await db.refresh(report)
    return report


# User suspension (deliberate, admin-accessible; separate from report resolution)

@router.post("/admin/users/{user_id}/suspend", status_code=status.HTTP_204_NO_CONTENT)
async def suspend_user(
    user_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    user.is_suspended = True
    await db.commit()
    await revoke_all_refresh_tokens(user_id)  # kill sessions immediately


@router.post("/admin/users/{user_id}/unsuspend", status_code=status.HTTP_204_NO_CONTENT)
async def unsuspend_user(
    user_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    user.is_suspended = False
    await db.commit()
