"""User reporting + admin moderation. Resolving acts on the whole target (all pending
reports for it flip together): resolving a reported post tombstones it; reported catalog
data is left for a manual fix. User suspension is a separate, deliberate admin action."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user, require_staff
from app.api.reviews import _take_down, resync_latest_version
from app.core import realtime
from app.core.database import get_db
from app.integrations import s3_media
from app.core.ratelimit import rate_limit
from app.models.messaging import Message
from app.models.social import Report, ReportStatus, Review
from app.models.user import User
from app.schemas.admin import AdminReportListResponse, AdminReportResponse
from app.schemas.report import ReportCreateRequest, ReportResponse
from app.services import moderation, ratings
from app.services import messaging as messaging_svc
from app.workers import search_tasks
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
        try:  # someone removed from a group can still report what they were sent there
            await messaging_svc.require_reader(db, target.conversation_id, current_user.id, target.id)
        except HTTPException:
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

def _excerpt(text: str | None, limit: int = 140) -> str | None:
    """One-line preview of a body of text for the queue."""
    if not text:
        return None
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "\u2026"


async def _target_context(db: AsyncSession, content_type: str, object_id: int):
    """(owner_user_id, preview) for a reported object, so the queue reads without a second hop."""
    if content_type == "reviews":
        review = await db.get(Review, object_id)
        if review is None:
            return None, None
        return review.user_id, _excerpt(review.text or review.title) or "(no text)"
    if content_type == "messages":
        message = await db.get(Message, object_id)
        if message is None:
            return None, None
        return message.sender_id, _excerpt(message.text) or f"({message.message_type.value} message)"
    if content_type == "users":
        user = await db.get(User, object_id)
        return (user.id, f"@{user.username}") if user else (None, None)

    model = ratings.ORDER_MODELS.get(content_type)
    if model is None:
        return None, None
    entity = await db.get(model, object_id)
    if entity is None:
        return None, None
    name = getattr(entity, "title", None) or getattr(entity, "name", None)
    return None, name or f"{content_type} #{object_id}"


@router.get("/admin/reports", response_model=AdminReportListResponse)
async def list_reports(
    category: str | None = Query(None, pattern="^(moderation|data)$"),
    status_filter: ReportStatus = Query(ReportStatus.PENDING, alias="status"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """The moderation queue, oldest first, each row carrying who reported what and a preview
    of the thing itself - judging a report from ids alone is not workable."""
    where = [Report.status == status_filter]
    if category == "moderation":
        where.append(Report.content_type.in_(MODERATION_TYPES))
    elif category == "data":
        where.append(Report.content_type.in_(DATA_TYPES))
    total = await db.scalar(select(func.count()).select_from(Report).where(*where))
    rows = (await db.execute(
        select(Report).where(*where).order_by(Report.created_at).limit(limit).offset(offset)
    )).scalars().all()

    # how many people reported the same target (a pile-on is the strongest signal in the queue)
    targets = {(r.content_type, r.object_id) for r in rows}
    counts: dict[tuple[str, int], int] = {}
    if targets:
        count_rows = await db.execute(
            select(Report.content_type, Report.object_id, func.count())
            .where(
                Report.status == ReportStatus.PENDING,
                tuple_(Report.content_type, Report.object_id).in_(targets),
            )
            .group_by(Report.content_type, Report.object_id)
        )
        counts = {(ct, oid): n for ct, oid, n in count_rows.all()}

    context = {
        (r.content_type, r.object_id): await _target_context(db, r.content_type, r.object_id)
        for r in {(r.content_type, r.object_id): r for r in rows}.values()
    }
    names = await moderation.usernames(
        db, {r.user_id for r in rows} | {owner for owner, _ in context.values()}
    )

    items = []
    for report in rows:
        owner_id, preview = context[(report.content_type, report.object_id)]
        items.append(AdminReportResponse(
            id=report.id,
            content_type=report.content_type,
            object_id=report.object_id,
            reason=report.reason,
            status=report.status,
            created_at=report.created_at,
            resolved_at=report.resolved_at,
            resolved_by_id=report.resolved_by_id,
            reporter_id=report.user_id,
            reporter_username=names.get(report.user_id),
            target_user_id=owner_id,
            target_username=names.get(owner_id),
            target_preview=preview,
            report_count=counts.get((report.content_type, report.object_id), 1),
            category="moderation" if report.content_type in MODERATION_TYPES else "data",
        ))
    return AdminReportListResponse(items=items, total=total or 0, limit=limit, offset=offset)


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
    moderation.log_action(db, _staff.id, "report.resolve", report.content_type, report.object_id)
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
    if report.content_type == "reviews" and review is not None:
        search_tasks.enqueue_post_sync(review.id)
        await resync_latest_version(db, review)
    enqueue_artist_rating_recompute(artists)
    enqueue_series_rating_recompute(series)
    if taken_down_msg is not None:
        conv_id, msg_id, to_destroy = taken_down_msg
        if to_destroy is not None:
            await s3_media.delete_media(to_destroy[0])
        event = {"type": realtime.EV_MESSAGE_DELETED, "conversation_id": conv_id, "message_id": msg_id}
        await realtime.publish_many(
            [p.user_id for p in await messaging_svc.active_participants(db, conv_id)], event)
    await db.refresh(report)
    return report


@router.post("/admin/reports/{report_id}/dismiss", response_model=ReportResponse)
async def dismiss_report(
    report_id: int, _staff: User = Depends(require_staff), db: AsyncSession = Depends(get_db),
):
    report = await _settle(db, report_id, ReportStatus.DISMISSED, _staff)
    moderation.log_action(db, _staff.id, "report.dismiss", report.content_type, report.object_id)
    await db.commit()
    await db.refresh(report)
    return report

