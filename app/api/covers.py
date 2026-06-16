"""User-submitted alternative album covers + admin moderation.

A subscriber uploads an image straight to Cloudinary (signed), confirms it, and we
create a PENDING Cover (colors extracted like imported covers). Admins/superusers
review the queue and approve (goes live) or disapprove (asset deleted, row kept).
The uploader gets a push notification on the decision.
"""
from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_premium, require_staff
from app.core.cache import cache_public
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations.cloudinary_uploads import (
    CloudinaryError,
    build_signed_upload,
    destroy_image,
    fetch_image,
    public_id_for_cover,
)
from app.models.media import Cover, CoverStatus
from app.models.music import Project
from app.models.user import User
from app.schemas.cover import (
    ConfirmCoverRequest,
    CoverResponse,
    CoverUploadUrlResponse,
    PendingCoversResponse,
)
from app.schemas.detail import CoverDetailResponse
from app.services.catalog import covers as detail_svc
from app.utils.colors import COLOR_FIELDS, process_album_colors
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)

router = APIRouter(tags=["covers"])


def _notify(user_id: int | None, title: str, body: str, data: dict) -> None:
    """Best-effort push; never fail the request on a queue/broker hiccup."""
    if not user_id:
        return
    try:
        enqueue_push(user_id, title, body, data)
    except Exception:  # pragma: no cover - fire-and-forget
        logger.warning("cover decision push failed for user %s", user_id)


# User upload (subscribers only)

@router.post(
    "/projects/{project_id}/covers/upload-url",
    response_model=CoverUploadUrlResponse,
    dependencies=[Depends(rate_limit(20, 300, "coveruploadurl"))],
)
async def cover_upload_url(
    project_id: int,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    """Mint a signed Cloudinary upload for a new alternative cover on this project."""
    if await db.get(Project, project_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    token = secrets.token_hex(8)
    public_id = public_id_for_cover(project_id, current_user.id, token)
    try:
        params = build_signed_upload(public_id)
    except CloudinaryError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Image uploads are not available right now.",
        )
    return CoverUploadUrlResponse(**params, token=token)


@router.post(
    "/projects/{project_id}/covers",
    response_model=CoverResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(20, 300, "coverconfirm"))],
)
async def confirm_cover(
    project_id: int,
    data: ConfirmCoverRequest,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    """Read the just-uploaded asset back, extract colors, create a PENDING cover."""
    if await db.get(Project, project_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

    public_id = public_id_for_cover(project_id, current_user.id, data.token)
    try:
        result = await fetch_image(public_id)
    except CloudinaryError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not read the uploaded image."
        )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No uploaded image found; upload to Cloudinary first.",
        )
    url, colors, moderation = result
    if moderation == "rejected":  # automated pre-filter before the manual queue
        await destroy_image(public_id)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="That image was rejected by content moderation.",
        )

    palette = process_album_colors(colors)
    # Position 1 is the imported primary cover; user uploads take the next free slot.
    for _ in range(5):
        max_pos = await db.scalar(
            select(func.max(Cover.position)).where(
                Cover.content_type == "projects", Cover.object_id == project_id
            )
        )
        cover = Cover(
            image=url,
            public_id=public_id,
            content_type="projects",
            object_id=project_id,
            position=(max_pos or 1) + 1,
            status=CoverStatus.PENDING,
            added_by_id=current_user.id,
            **{f: palette[f] for f in COLOR_FIELDS},
        )
        db.add(cover)
        try:
            await db.commit()
            await db.refresh(cover)
            return cover
        except IntegrityError:
            await db.rollback()
            # Same upload confirmed twice -> return the existing row (idempotent).
            existing = await db.scalar(select(Cover).where(Cover.image == url))
            if existing is not None:
                return existing
            # Otherwise a position race; recompute and retry.
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="Could not save the cover, please try again."
    )


# Admin moderation (admins + superusers)

@router.get("/admin/covers/pending", response_model=PendingCoversResponse)
async def list_pending_covers(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Paginated queue of user covers awaiting review (oldest first)."""
    where = Cover.status == CoverStatus.PENDING
    total = await db.scalar(select(func.count()).select_from(Cover).where(where))
    rows = (await db.execute(
        select(Cover).where(where).order_by(Cover.id).limit(limit).offset(offset)
    )).scalars().all()
    return PendingCoversResponse(items=rows, total=total or 0, limit=limit, offset=offset)


async def _get_pending(cover_id: int, db: AsyncSession) -> Cover:
    cover = await db.get(Cover, cover_id)
    if cover is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cover not found.")
    return cover


@router.post("/admin/covers/{cover_id}/approve", response_model=CoverResponse)
async def approve_cover(
    cover_id: int,
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    cover = await _get_pending(cover_id, db)
    cover.status = CoverStatus.APPROVED
    await db.commit()
    await db.refresh(cover)
    _notify(
        cover.added_by_id, "Cover approved",
        "Your album cover was approved and is now live.",
        {"type": "cover_decision", "cover_id": cover.id, "project_id": cover.object_id,
         "status": "approved"},
    )
    return cover


@router.post("/admin/covers/{cover_id}/disapprove", response_model=CoverResponse)
async def disapprove_cover(
    cover_id: int,
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reject a cover: delete the Cloudinary asset, keep the row for the record."""
    cover = await _get_pending(cover_id, db)
    if cover.public_id:
        await destroy_image(cover.public_id)
    cover.status = CoverStatus.DISAPPROVED
    await db.commit()
    await db.refresh(cover)
    _notify(
        cover.added_by_id, "Cover not approved",
        "Your album cover wasn't approved this time.",
        {"type": "cover_decision", "cover_id": cover.id, "project_id": cover.object_id,
         "status": "disapproved"},
    )
    return cover


# Public detail view (CDN-cacheable)

@router.get(
    "/covers/{cover_id}",
    response_model=CoverDetailResponse,
    dependencies=[Depends(cache_public())],
)
async def cover_detail(cover_id: int, db: AsyncSession = Depends(get_db)):
    cover = await detail_svc.get_cover_detail(db, cover_id)
    if cover is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cover not found.")
    return cover
