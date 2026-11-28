"""Finish a video once MediaConvert has transcoded it: length check, NSFW moderation across
the captured frames (posts only), poster renditions, then `ready`.

A post video is only `ready` once its frames have passed, and the app publishes on `ready`,
so an unchecked video is never public (D13). A frame moderation couldn't answer, even after
retries, refuses the clip (`unchecked`) rather than passing it. Posts made the old way
(post first, video attached later) get their video URL only after the check, and are taken
down on a rejection exactly as a report would.
"""
from __future__ import annotations

import asyncio
import io
import logging

from PIL import Image, ImageStat
from sqlalchemy import select

from app.core.config import settings
from app.core.database import async_session_factory
from app.integrations import mediaconvert, s3_media
from app.models.social import ReviewMedia
from app.models.videos import VideoJobStatus
from app.services import video_jobs
from app.services.renditions import ImageRejected, generate
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)

# Polling rather than EventBridge: one more moving part is not worth it for a job that takes
# tens of seconds. The app is waiting on this to send/publish, so poll often at first (a status
# lookup is free), then back off for the rare slow job.
_FAST_POLL_SECONDS = 3
_FAST_POLLS = 60          # the first 3 minutes
_SLOW_POLL_SECONDS = 20
_MAX_POLLS = _FAST_POLLS + 80  # ~30 minutes in all; a 60s clip not done by then isn't going to be
# Frames checked with Rekognition at once.
_MODERATION_CONCURRENCY = 5


def _next_poll(retries: int) -> int:
    return _FAST_POLL_SECONDS if retries < _FAST_POLLS else _SLOW_POLL_SECONDS


def enqueue_finalize(job_id: str, prefix: str, version: int, user_id: int) -> None:
    finalize_video.apply_async(args=[job_id, prefix, version, user_id], countdown=_FAST_POLL_SECONDS)


@celery_app.task(name="app.workers.video_tasks.finalize_video", bind=True)
def finalize_video(self, job_id: str, prefix: str, version: int, user_id: int) -> None:
    run_async(_finalize(self, job_id, prefix, version, user_id))


async def _finalize(task, job_id: str, prefix: str, version: int, user_id: int) -> None:
    try:
        status, error, duration_ms = await mediaconvert.job_state(job_id)
    except mediaconvert.MediaConvertError as exc:
        logger.warning("job %s lookup failed: %s", job_id, exc)
        await video_jobs.mark(prefix, VideoJobStatus.FAILED)
        return

    if status in ("SUBMITTED", "PROGRESSING"):
        if task.request.retries >= _MAX_POLLS:
            logger.warning("job %s still %s after %d polls; giving up", job_id, status, _MAX_POLLS)
            await video_jobs.mark(prefix, VideoJobStatus.FAILED)
            return
        raise task.retry(countdown=_next_poll(task.request.retries), max_retries=_MAX_POLLS)

    if status != "COMPLETE":
        logger.warning("job %s ended %s: %s", job_id, status, error)
        await s3_media.delete_media(prefix)
        await video_jobs.mark(prefix, VideoJobStatus.FAILED)
        return

    mp4_key = await _locate_mp4(prefix, version)
    if mp4_key is None:
        logger.warning("job %s completed but wrote no mp4 under %s", job_id, prefix)
        await video_jobs.mark(prefix, VideoJobStatus.FAILED)
        return
    await s3_media.finalize_object(mp4_key, "video/mp4")

    # The transcode stops at the limit + 1s, so anything longer than the limit was too long.
    limit_ms = (settings.MESSAGE_VIDEO_MAX_SECONDS if prefix.startswith("dm/") else settings.POST_VIDEO_MAX_SECONDS) * 1000
    if duration_ms is not None and duration_ms > limit_ms + 500:
        logger.info("video %s refused: %d ms over the %d ms limit", prefix, duration_ms, limit_ms)
        await video_jobs.mark(prefix, VideoJobStatus.TOO_LONG)
        await _take_down(prefix, notify=False)
        return

    frames = await _read_frames(prefix, version)
    # Checked before it can be seen: `ready` is what publishes it. DM media is exempt, same as
    # DM photos: private, reportable, not scanned.
    if not prefix.startswith("dm/"):
        verdict = await _frames_verdict(frames)
        if verdict == "rejected":
            logger.info("video %s rejected by frame moderation", prefix)
            # Mark first, so a post not created yet is refused instead of racing the takedown.
            await video_jobs.mark(prefix, VideoJobStatus.REJECTED)
            await _take_down(prefix)
            return
        if verdict == "unchecked":
            logger.warning("video %s refused: moderation unavailable", prefix)
            await video_jobs.mark(prefix, VideoJobStatus.UNCHECKED)
            await _take_down(prefix, notify=False)
            await _alert_moderation_down()
            return

    await _make_poster(prefix, version, frames)
    await _record_video(prefix, s3_media.cdn_url(mp4_key))
    await video_jobs.mark(prefix, VideoJobStatus.READY, url=s3_media.cdn_url(mp4_key))

    # The frames were only ever moderation input; the poster is what we serve.
    await s3_media.delete_prefix(settings.S3_MEDIA_BUCKET, s3_media.frames_prefix(prefix, version))
    await s3_media.delete_upload(s3_media.upload_key(user_id, prefix.rsplit("/", 1)[-1]))


async def _locate_mp4(prefix: str, version: int) -> str | None:
    """MediaConvert names the output from the input basename plus the NameModifier, so read
    the key back rather than reconstructing it."""
    keys = await s3_media.list_keys(f"{prefix}/v{version}/")
    return next((k for k in sorted(keys) if k.endswith(".mp4")), None)


async def _read_frames(prefix: str, version: int) -> list[tuple[str, bytes]]:
    frames = []
    for key in sorted(await s3_media.list_keys(s3_media.frames_prefix(prefix, version))):
        data = await s3_media.read_media(key)
        if data is not None:
            frames.append((key, data))
    return frames


async def _record_video(prefix: str, url: str) -> None:
    from app.models.messaging import Message

    async with async_session_factory() as session:
        async with session.begin():
            media = await session.scalar(
                select(ReviewMedia).where(ReviewMedia.public_id == prefix)
            )
            if media is not None:
                media.url = url
                return
            message = await session.scalar(select(Message).where(Message.public_id == prefix))
            if message is not None:
                message.media_url = url


async def _make_poster(prefix: str, version: int, frames: list[tuple[str, bytes]]) -> None:
    """Build the poster renditions and record the URL, plus the real dimensions the post was
    created without."""
    data = _best_frame(frames)
    if data is None:
        return
    try:
        result = await _generate(data)
    except ImageRejected as exc:
        logger.warning("poster frame for %s unusable: %s", prefix, exc)
        return
    url = await s3_media.store_renditions(s3_media.poster_prefix(prefix), version, result)
    await _record_poster(prefix, url, result.width, result.height)
    await video_jobs.set_fields(prefix, poster_url=url, width=result.width, height=result.height)


async def _record_poster(prefix: str, url: str, width: int, height: int) -> None:
    from app.models.messaging import Message

    async with async_session_factory() as session:
        async with session.begin():
            media = await session.scalar(
                select(ReviewMedia).where(ReviewMedia.public_id == prefix)
            )
            if media is not None:
                media.poster_url, media.width, media.height = url, width, height
                return
            message = await session.scalar(select(Message).where(Message.public_id == prefix))
            if message is not None:
                message.poster_url, message.width, message.height = url, width, height


async def _generate(data: bytes):
    import asyncio

    return await asyncio.to_thread(generate, data, "poster")


def _best_frame(frames: list[tuple[str, bytes]]) -> bytes | None:
    """Pick the frame with the most going on in it.

    Clips very often open on black or a fade, so frame zero makes a poor poster. Standard
    deviation of luminance is a cheap stand-in for "has visible content".
    """
    if not frames:
        return None
    best, best_score = None, -1.0
    for _key, data in frames:
        try:
            image = Image.open(io.BytesIO(data)).convert("L")
            score = ImageStat.Stat(image).stddev[0]
        except Exception:
            continue
        if score > best_score:
            best, best_score = data, score
    return best or frames[0][1]


# Waits between attempts at a frame moderation didn't answer (Rekognition throttling or a blip).
_MODERATION_RETRY_DELAYS = (1.0, 3.0, 9.0)


async def _frames_verdict(frames: list[tuple[str, bytes]]) -> str:
    """"ok", "rejected", or "unchecked" (some frame got no answer after every retry). Image
    moderation over the captured frames instead of video moderation over the clip, a few
    frames at a time. Moderation switched off (MEDIA_MODERATION unset) passes everything."""
    if not settings.MEDIA_MODERATION:
        return "ok"
    if not frames:
        return "unchecked"  # nothing to look at is not the same as nothing wrong
    gate = asyncio.Semaphore(_MODERATION_CONCURRENCY)

    async def check(key: str, data: bytes) -> str:
        for attempt in range(len(_MODERATION_RETRY_DELAYS) + 1):
            async with gate:
                try:
                    return "rejected" if await s3_media.moderate(data) == "rejected" else "ok"
                except s3_media.MediaError as exc:
                    logger.warning("frame moderation failed for %s (attempt %d): %s", key, attempt + 1, exc)
            if attempt < len(_MODERATION_RETRY_DELAYS):
                await asyncio.sleep(_MODERATION_RETRY_DELAYS[attempt])
        return "unchecked"

    verdicts = await asyncio.gather(*(check(k, d) for k, d in frames))
    if "rejected" in verdicts:
        return "rejected"
    return "unchecked" if "unchecked" in verdicts else "ok"


async def _alert_moderation_down() -> None:
    """Every post video is being refused while moderation is down: tell staff, once an hour."""
    from app.core.redis import mark_once
    from app.integrations.email import send_staff_alert_email
    try:
        if await mark_once("alert:video-moderation-down", 3600):
            await send_staff_alert_email(
                "Video moderation isn't answering",
                "Rekognition failed on a video's frames after every retry, so the video was refused "
                "instead of posted unchecked. Until it recovers, every post video is refused. "
                "Check the worker logs for 'frame moderation failed'.",
            )
    except Exception:
        logger.warning("moderation-down alert failed", exc_info=True)


async def _take_down(prefix: str, notify: bool = True) -> None:
    """Delete the media and tombstone the post, the same path a moderation report takes.
    [notify] = tell the author it broke the rules (not for a too-long or unchecked clip)."""
    from app.api.reviews import _take_down as take_down_review
    from app.models.social import Review
    from app.workers import notification_tasks, search_tasks
    from app.workers.rating_tasks import (
        enqueue_artist_rating_recompute, enqueue_series_rating_recompute,
    )

    await s3_media.delete_media(prefix)
    async with async_session_factory() as session:
        media = await session.scalar(select(ReviewMedia).where(ReviewMedia.public_id == prefix))
        if media is None:
            return
        review = await session.get(Review, media.review_id)
        if review is None or review.is_deleted:
            return
        artists, series = await take_down_review(session, review)
        await session.commit()

    search_tasks.enqueue_post_sync(media.review_id)
    enqueue_artist_rating_recompute(artists)
    enqueue_series_rating_recompute(series)
    if notify:
        notification_tasks.enqueue_post_removed_notification(media.review_id)
    logger.info("took down review %s after frame moderation rejected %s", media.review_id, prefix)
