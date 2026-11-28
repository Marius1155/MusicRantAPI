"""Attach a processed video (see app.models.videos) to the message or post that carries it."""
from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.models.videos import VideoJob, VideoJobStatus


async def take_ready(db: AsyncSession, job_id: int, user_id: int, purpose: str,
                     conversation_id: int | None = None) -> VideoJob:
    """The caller's finished job for this purpose, marked consumed (in the caller's
    transaction). Anything else is refused with a reason the app can show."""
    job = await db.scalar(select(VideoJob).where(VideoJob.id == job_id).with_for_update())
    if (job is None or job.user_id != user_id or job.purpose != purpose
            or (purpose == "dm" and job.conversation_id != conversation_id)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Video not found.")
    if job.status == VideoJobStatus.PROCESSING:
        raise HTTPException(status.HTTP_409_CONFLICT, "That video is still processing.")
    if job.status == VideoJobStatus.REJECTED:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That video can't be posted.")
    if job.status == VideoJobStatus.UNCHECKED:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "We couldn't check that video right now. Try posting it again in a few minutes.")
    if job.status == VideoJobStatus.TOO_LONG:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Videos can be up to a minute long.")
    if job.status != VideoJobStatus.READY or not job.url:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That video couldn't be processed.")
    if job.consumed:
        raise HTTPException(status.HTTP_409_CONFLICT, "That video was already sent.")
    job.consumed = True
    return job


async def mark(prefix: str, status_: str, **fields) -> None:
    """Worker side: record progress on the job for this storage prefix, if there is one
    (clips sent the old way, before jobs existed, have none)."""
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                update(VideoJob).where(VideoJob.prefix == prefix).values(status=status_, **fields)
            )


async def set_fields(prefix: str, **fields) -> None:
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(update(VideoJob).where(VideoJob.prefix == prefix).values(**fields))
