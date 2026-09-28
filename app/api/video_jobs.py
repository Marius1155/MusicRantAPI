"""Video processing ahead of sending/posting.

1. the app uploads the clip (existing upload-url endpoints),
2. POST /videos starts the transcode (and, for posts, frame moderation),
3. the app polls GET /videos/{id} until `ready`,
4. it sends the message / creates the post with `video_job`.

So a video is playable the moment its message or post appears. DM video is not NSFW-scanned
(DMs are private and reportable, same as photos); post video is.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.integrations import s3_media
from app.models.user import User
from app.models.videos import VideoJob
from app.services import media_uploads
from app.services import messaging as msg_svc

router = APIRouter(prefix="/videos", tags=["videos"])


class StartVideoRequest(BaseModel):
    token: str = Field(min_length=1, max_length=100)  # the upload's media token
    purpose: Literal["post", "dm"]
    conversation_id: int | None = None


class VideoJobResponse(BaseModel):
    id: int
    status: str  # processing | ready | rejected | failed
    url: str | None = None
    poster_url: str | None = None
    width: int = 0
    height: int = 0


def _out(job: VideoJob) -> VideoJobResponse:
    return VideoJobResponse(id=job.id, status=job.status, url=job.url, poster_url=job.poster_url,
                            width=job.width, height=job.height)


@router.post("", response_model=VideoJobResponse, dependencies=[Depends(rate_limit(20, 300, "videojob"))])
async def start_video(
    body: StartVideoRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Start processing an uploaded clip. Idempotent per upload: a retry gets the same job."""
    if body.purpose == "dm":
        if body.conversation_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A message video needs its conversation.")
        await msg_svc.require_member(db, body.conversation_id, current_user.id)
        prefix = s3_media.dm_prefix(body.conversation_id, body.token)
    else:
        prefix = s3_media.post_prefix(current_user.id, body.token)

    existing = await db.scalar(select(VideoJob).where(VideoJob.prefix == prefix))
    if existing is not None:
        if existing.user_id != current_user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No uploaded video found.")
        return _out(existing)

    # Raises (400/422/502) if the upload is missing, too big, or MediaConvert refuses it.
    await media_uploads.start_video(prefix=prefix, user_id=current_user.id, token=body.token)
    job = VideoJob(user_id=current_user.id, purpose=body.purpose,
                   conversation_id=body.conversation_id if body.purpose == "dm" else None, prefix=prefix)
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return _out(job)


@router.get("/{job_id}", response_model=VideoJobResponse)
async def video_status(job_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    job = await db.get(VideoJob, job_id)
    if job is None or job.user_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Video not found.")
    return _out(job)
