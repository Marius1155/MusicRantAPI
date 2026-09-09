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

from app.api.auth import require_premium_or_staff, require_staff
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
from app.models.artist import Artist
from app.models.music import Project, ProjectArtist
from app.models.user import User
from app.schemas.admin import (
    AdminCoverListResponse,
    AdminCoverResponse,
    ReplaceCoverRequest,
)
from app.schemas.cover import ConfirmCoverRequest, CoverResponse, CoverUploadUrlResponse
from app.schemas.detail import CoverDetailResponse
from app.services import moderation
from app.services.cache_invalidation import purge_object_soon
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
    current_user: User = Depends(require_premium_or_staff),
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
    current_user: User = Depends(require_premium_or_staff),
    db: AsyncSession = Depends(get_db),
):
    """Read the just-uploaded asset back, extract colors, create a PENDING cover."""
    return await _ingest_upload(db, project_id, current_user.id, data.token, CoverStatus.PENDING)


async def _ingest_upload(
    db: AsyncSession, project_id: int, uploader_id: int, token: str, new_status: CoverStatus
) -> Cover:
    """Read back a just-uploaded Cloudinary asset and store it as a cover in [new_status]."""
    if await db.get(Project, project_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

    public_id = public_id_for_cover(project_id, uploader_id, token)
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
    url, colors, verdict = result
    if verdict == "rejected":  # automated pre-filter before the manual queue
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
            status=new_status,
            added_by_id=uploader_id,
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

@router.get("/admin/covers/pending", response_model=AdminCoverListResponse)
async def list_pending_covers(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """The review queue, oldest first. Each row carries the album it belongs to, its current
    artwork and who submitted it, because a cover can only be judged against those."""
    where = Cover.status == CoverStatus.PENDING
    total = await db.scalar(select(func.count()).select_from(Cover).where(where))
    rows = (await db.execute(
        select(Cover).where(where).order_by(Cover.id).limit(limit).offset(offset)
    )).scalars().all()

    project_ids = {c.object_id for c in rows}
    titles: dict[int, str] = {}
    artists: dict[int, str] = {}
    live: dict[int, str] = {}
    if project_ids:
        titles = dict((await db.execute(
            select(Project.id, Project.title).where(Project.id.in_(project_ids))
        )).all())
        # the lead credit, for telling two same-titled albums apart
        artists = dict((await db.execute(
            select(ProjectArtist.project_id, Artist.name)
            .join(Artist, Artist.id == ProjectArtist.artist_id)
            .where(ProjectArtist.project_id.in_(project_ids), ProjectArtist.position == 1)
        )).all())
        live = dict((await db.execute(
            select(Cover.object_id, Cover.image).where(
                Cover.content_type == "projects",
                Cover.object_id.in_(project_ids),
                Cover.position == 1,
            )
        )).all())

    names = await moderation.usernames(db, {c.added_by_id for c in rows})
    items = [
        AdminCoverResponse(
            id=c.id, object_id=c.object_id, image=c.image, status=c.status.value,
            position=c.position,
            project_title=titles.get(c.object_id),
            project_artist=artists.get(c.object_id),
            current_image=live.get(c.object_id),
            added_by_id=c.added_by_id,
            added_by_username=names.get(c.added_by_id),
        )
        for c in rows
    ]
    return AdminCoverListResponse(items=items, total=total or 0, limit=limit, offset=offset)


async def _get_pending(cover_id: int, db: AsyncSession) -> Cover:
    cover = await db.get(Cover, cover_id)
    if cover is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cover not found.")
    return cover


@router.post("/admin/covers/{cover_id}/approve", response_model=CoverResponse)
async def approve_cover(
    cover_id: int,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    cover = await _get_pending(cover_id, db)
    cover.status = CoverStatus.APPROVED
    moderation.log_action(db, admin.id, "cover.approve", "covers", cover.id)
    await db.commit()
    purge_object_soon("projects", cover.object_id)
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
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reject a cover: delete the Cloudinary asset, keep the row for the record."""
    cover = await _get_pending(cover_id, db)
    if cover.public_id:
        await destroy_image(cover.public_id)
    cover.status = CoverStatus.DISAPPROVED
    moderation.log_action(db, admin.id, "cover.disapprove", "covers", cover.id)
    await db.commit()
    purge_object_soon("projects", cover.object_id)
    await db.refresh(cover)
    _notify(
        cover.added_by_id, "Cover not approved",
        "Your album cover wasn't approved this time.",
        {"type": "cover_decision", "cover_id": cover.id, "project_id": cover.object_id,
         "status": "disapproved"},
    )
    return cover


@router.post("/admin/covers/{cover_id}/replace", response_model=CoverResponse)
async def replace_cover(
    cover_id: int,
    data: ReplaceCoverRequest,
    admin: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Turn down a submission and put the admin's own artwork live in its place.

    The admin uploads through the ordinary signed-upload route first, then posts that token
    here: the submitted cover is disapproved (asset destroyed) and the replacement is stored
    already approved, so the album is never left without artwork in between.
    """
    cover = await _get_pending(cover_id, db)
    if cover.status != CoverStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That cover has already been reviewed."
        )

    # Store the replacement first: if the upload turns out to be unreadable or gets rejected by
    # moderation, _ingest_upload raises and the original submission is left untouched.
    replacement = await _ingest_upload(
        db, cover.object_id, admin.id, data.token, CoverStatus.APPROVED
    )

    if cover.public_id:
        await destroy_image(cover.public_id)
    cover.status = CoverStatus.DISAPPROVED
    moderation.log_action(
        db, admin.id, "cover.replace", "covers", cover.id,
        f"replaced by cover {replacement.id}",
    )
    await db.commit()
    await db.refresh(replacement)
    purge_object_soon("projects", cover.object_id)

    _notify(
        cover.added_by_id, "Cover not approved",
        "Your album cover wasn't approved this time.",
        {"type": "cover_decision", "cover_id": cover.id, "project_id": cover.object_id,
         "status": "disapproved"},
    )
    return replacement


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
