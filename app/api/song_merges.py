"""Duplicate-song merge requests: subscribers propose, admins decide.

MusicBrainz holds several recordings of one song by one artist, which splits a song's rating
across rows because a review points at a single song id. Merging is destructive and
irreversible, so nothing merges without an admin approving it. The detector
(scripts/detect_song_merges.py) and user submissions share this one queue.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_premium, require_staff
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.models.artist import Artist
from app.models.music import Project, ProjectSong, Song, SongArtist
from app.models.social import MergeSource, MergeStatus, SongMergeRequest
from app.models.user import User
from app.schemas.song_merge import (
    BulkApproveRequest, BulkApproveResponse, MergeRequestCreate, MergeRequestResponse,
    PendingMergeItem, PendingMergesResponse, SongBrief,
)
from app.services.song_merge import MergeError, merge_songs
from app.workers import search_tasks
from app.workers.notification_tasks import enqueue_push

logger = logging.getLogger(__name__)

router = APIRouter(tags=["song-merges"])

# A day's worth. Deliberately small: each request costs an admin a decision, and the queue is
# already fed at scale by the detector.
USER_MERGE_REQUESTS_PER_DAY = 5


def _notify(user_id: int | None, title: str, body: str, data: dict) -> None:
    """Best-effort push; never fail the request on a queue hiccup."""
    if not user_id:
        return
    try:
        enqueue_push(user_id, title, body, data)
    except Exception:  # pragma: no cover - fire-and-forget
        logger.warning("merge decision push failed for user %s", user_id)


async def _brief(db: AsyncSession, song_id: int) -> SongBrief | None:
    song = await db.get(Song, song_id)
    if song is None:
        return None
    artists = [r[0] for r in (await db.execute(
        select(Artist.name).join(SongArtist, SongArtist.artist_id == Artist.id)
        .where(SongArtist.song_id == song_id).order_by(SongArtist.position)
    )).all()]
    projects = [r[0] for r in (await db.execute(
        select(Project.title).join(ProjectSong, ProjectSong.project_id == Project.id)
        .where(ProjectSong.song_id == song_id).limit(10)
    )).all()]
    return SongBrief(
        id=song.id, title=song.title, length=song.length, isrc=song.isrc,
        musicbrainz_id=song.musicbrainz_id, artists=artists, projects=projects,
        reviews_count=song.reviews_count,
    )


# Subscriber submission

@router.post(
    "/songs/{song_id}/merge-requests",
    response_model=MergeRequestResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(USER_MERGE_REQUESTS_PER_DAY, 86400, "songmerge"))],
)
async def request_song_merge(
    song_id: int,
    body: MergeRequestCreate,
    current_user: User = Depends(require_premium),
    db: AsyncSession = Depends(get_db),
):
    """Report that two songs are the same recording. Queued for an admin, never applied here."""
    if song_id == body.other_song_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="A song can't be merged with itself."
        )
    a, b = await db.get(Song, song_id), await db.get(Song, body.other_song_id)
    if a is None or b is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found.")

    # The server picks the survivor so two users reporting the same pair from opposite
    # directions produce one request, not two mirror images. Most-placed song wins; ties go
    # to the lower id, matching the detector's rule.
    counts = {
        s.id: await db.scalar(
            select(func.count()).select_from(ProjectSong).where(ProjectSong.song_id == s.id)
        ) or 0
        for s in (a, b)
    }
    winner, loser = sorted((a, b), key=lambda s: (-counts[s.id], s.id))

    existing = await db.scalar(
        select(SongMergeRequest).where(
            or_(
                (SongMergeRequest.winner_song_id == winner.id)
                & (SongMergeRequest.loser_song_id == loser.id),
                (SongMergeRequest.winner_song_id == loser.id)
                & (SongMergeRequest.loser_song_id == winner.id),
            )
        ).limit(1)
    )
    if existing is not None:
        # Includes REJECTED: an admin already said these are different songs.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="These songs have already been reported.",
        )

    request = SongMergeRequest(
        winner_song_id=winner.id, loser_song_id=loser.id,
        status=MergeStatus.PENDING, source=MergeSource.USER,
        requested_by_id=current_user.id, note=body.note,
    )
    db.add(request)
    await db.commit()
    await db.refresh(request)
    return request


# Admin moderation (admins + superusers)

@router.get("/admin/song-merges/pending", response_model=PendingMergesResponse)
async def list_pending_merges(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    source: str | None = Query(None, pattern="^(detected|user)$"),
    _staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """The review queue, oldest first, with both songs inlined."""
    where = [SongMergeRequest.status == MergeStatus.PENDING]
    if source:
        where.append(SongMergeRequest.source == MergeSource(source))
    total = await db.scalar(select(func.count()).select_from(SongMergeRequest).where(*where))
    rows = (await db.execute(
        select(SongMergeRequest).where(*where)
        .order_by(SongMergeRequest.date_created, SongMergeRequest.id)
        .limit(limit).offset(offset)
    )).scalars().all()

    items = []
    for r in rows:
        item = PendingMergeItem.model_validate(r, from_attributes=True)
        item.winner = await _brief(db, r.winner_song_id)
        item.loser = await _brief(db, r.loser_song_id)
        items.append(item)
    return PendingMergesResponse(items=items, total=total or 0, limit=limit, offset=offset)


async def _get_pending(request_id: int, db: AsyncSession) -> SongMergeRequest:
    request = await db.get(SongMergeRequest, request_id)
    if request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Merge request not found.")
    if request.status is not MergeStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This request was already {request.status.value}.",
        )
    return request


@router.post("/admin/song-merges/{request_id}/approve", response_model=MergeRequestResponse)
async def approve_merge(
    request_id: int,
    staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Apply the merge. Destructive and not undone by any endpoint here."""
    request = await _get_pending(request_id, db)
    try:
        result = await merge_songs(db, request, reviewer_id=staff.id)
    except MergeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    await db.commit()
    await db.refresh(request)
    # The loser row is gone (merge_songs deletes it), so its search document has to go too.
    # A document left behind still ranks, then hydrates from Postgres to nothing - the user
    # gets a blank row. The winner is re-indexed because it absorbed the loser's placements.
    search_tasks.enqueue_song_merge_sync(result["winner_id"], result["loser_id"])
    _notify(
        request.requested_by_id, "Songs merged",
        "Thanks - the duplicate you reported has been merged.",
        {"type": "merge_decision", "request_id": request.id,
         "song_id": request.winner_song_id, "status": "approved"},
    )
    return request


@router.post("/admin/song-merges/{request_id}/reject", response_model=MergeRequestResponse)
async def reject_merge(
    request_id: int,
    staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Mark the pair as genuinely different. The row stays so it can't be re-proposed."""
    request = await _get_pending(request_id, db)
    request.status = MergeStatus.REJECTED
    request.reviewed_by_id = staff.id
    request.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(request)
    _notify(
        request.requested_by_id, "Merge not applied",
        "Those turned out to be different recordings.",
        {"type": "merge_decision", "request_id": request.id, "status": "rejected"},
    )
    return request


@router.post("/admin/song-merges/bulk-approve", response_model=BulkApproveResponse)
async def bulk_approve_merges(
    body: BulkApproveRequest,
    staff: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
):
    """Approve a filtered, capped batch - the detector queues more than anyone can click.

    Each merge commits on its own: one bad pair must not roll back the rest, and a partial
    run is fine because the queue is the source of truth for what is left.
    """
    where = [
        SongMergeRequest.status == MergeStatus.PENDING,
        SongMergeRequest.source == MergeSource(body.source),
    ]
    if body.artist_id is not None:
        where.append(
            SongMergeRequest.winner_song_id.in_(
                select(SongArtist.song_id).where(SongArtist.artist_id == body.artist_id)
            )
        )

    rows = (await db.execute(
        select(SongMergeRequest).where(*where)
        .order_by(SongMergeRequest.date_created, SongMergeRequest.id)
        .limit(body.limit)
    )).scalars().all()

    approved = failed = 0
    for request in rows:
        try:
            result = await merge_songs(db, request, reviewer_id=staff.id)
            await db.commit()
            approved += 1
            # As in approve_merge: the merged-away song has to leave the search index too.
            search_tasks.enqueue_song_merge_sync(result["winner_id"], result["loser_id"])
        except Exception as exc:
            await db.rollback()
            failed += 1
            logger.warning("bulk approve skipped request %s: %s", request.id, exc)

    remaining = await db.scalar(select(func.count()).select_from(SongMergeRequest).where(*where))
    return BulkApproveResponse(approved=approved, failed=failed, remaining=remaining or 0)
