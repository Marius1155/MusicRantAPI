"""Shared upload lifecycle: presign, then confirm.

Every media endpoint does the same two things - hand out a presigned PUT, then read the bytes
back and turn them into renditions - so they all go through here rather than repeating the
sequence six times. Callers supply the role and the key prefix; this owns the order of
operations, which is the part that matters: nothing is written to the served bucket until the
bytes have been fetched, moderated and re-encoded by us.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
from dataclasses import dataclass

import httpx
from fastapi import HTTPException, status

from app.core.config import settings
from app.integrations import mediaconvert, s3_media
from app.services.renditions import DERIVED_ROLES, ImageRejected, RenditionSet, generate
from app.workers import video_tasks

logger = logging.getLogger(__name__)

_CONTENT_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp",
                  "HEIF": "image/heif", "MPO": "image/jpeg"}


@dataclass(frozen=True)
class UploadTicket:
    upload_url: str
    headers: dict[str, str]
    media_token: str
    expires_in: int
    # Set when the sender has already uploaded these exact bytes: the client skips the PUT
    # and goes straight to confirm, which reuses the stored object.
    deduped: bool = False


@dataclass(frozen=True)
class ConfirmedMedia:
    url: str            # the ceiling rendition; what gets stored on the row
    version: int
    width: int
    height: int
    colors: dict[str, str]


# Tokens come back from the client and become part of storage keys, so they are held to the
# shapes we hand out: our own random token, or "sha:" + a SHA-256 hex digest.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_DIGEST_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def check_token(token: str) -> None:
    ok = bool(_TOKEN_RE.match(token)) or (
        token.startswith("sha:") and bool(_DIGEST_RE.match(token[4:])))
    if not ok:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That upload token isn't valid.")


def _unavailable() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                         "Image uploads are not available right now.")


async def presign(
    user_id: int, content_type: str, size: int, *,
    video: bool = False, audio: bool = False, digest: str | None = None,
) -> UploadTicket:
    """A one-shot URL the client PUTs raw bytes to. The token identifies it at confirm.

    When the client supplies a content hash and this sender already stored those exact bytes,
    no URL is minted: the upload is skipped and confirm points at the existing object.
    """
    if not s3_media.configured():
        raise _unavailable()

    if digest and not _DIGEST_RE.match(digest):
        digest = None  # not a hash: just upload normally
    if digest:
        try:
            existing = await s3_media.prefix_exists(s3_media.dm_content_prefix(user_id, digest), 1)
        except s3_media.MediaError as exc:
            logger.warning("dedup lookup failed for %s: %s", digest[:12], exc)
            existing = None
        if existing:
            return UploadTicket(upload_url="", headers={}, media_token=f"sha:{digest}",
                                expires_in=0, deduped=True)

    # Validate before signing so a rejection is cheap, and log it: a 422 the client cannot
    # explain is undiagnosable from the access log alone.
    try:
        s3_media.validate_upload(content_type, size, video=video, audio=audio)
    except s3_media.MediaError as exc:
        logger.info("upload refused for user %s: %s (declared %s, %d bytes)",
                    user_id, exc, content_type, size)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    token = secrets.token_urlsafe(16)
    try:
        signed = await s3_media.build_upload_url(
            s3_media.upload_key(user_id, token), content_type, size, video=video, audio=audio,
        )
    except s3_media.MediaError as exc:
        logger.warning("presign failed for user %s: %s", user_id, exc)
        raise _unavailable() from exc
    return UploadTicket(
        upload_url=signed["upload_url"],
        headers=signed["headers"],
        media_token=token,
        expires_in=signed["expires_in"],
    )


async def _reuse(user_id: int, token: str) -> ConfirmedMedia | None:
    """A `sha:` token means the sender already has these bytes stored; point at them."""
    if not token.startswith("sha:"):
        return None
    prefix = s3_media.dm_content_prefix(user_id, token[4:])
    url = await s3_media.prefix_exists(prefix, 1)
    if url is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That upload is no longer available.")
    dimensions = await s3_media.stored_dimensions(prefix, 1)
    return ConfirmedMedia(url=url, version=1, width=dimensions[0], height=dimensions[1], colors={})


async def confirm(
    *,
    role: str,
    prefix: str,
    user_id: int,
    token: str,
    current_url: str | None,
    moderate: bool = True,
    video: bool = False,
) -> ConfirmedMedia:
    """Read the upload back, moderate it, generate renditions, store them.

    Order matters and is the whole point: the bytes are validated and re-encoded before
    anything lands in the bucket CloudFront serves, so a rejected upload was never public.
    """
    check_token(token)
    if token.startswith("sha:") and role != "dm":
        # A "sha:" token points at bytes already stored as a private message, which are never
        # moderated. Accepting one here would put an unscanned image on a public post,
        # profile or cover.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That upload token isn't valid.")
    reused = await _reuse(user_id, token)
    if reused is not None:
        return reused

    key = s3_media.upload_key(user_id, token)
    limit = settings.MEDIA_MAX_VIDEO_BYTES if video else settings.MEDIA_MAX_UPLOAD_BYTES
    try:
        data = await s3_media.read_upload(key, max_bytes=limit)
    except s3_media.UploadTooLarge as exc:
        logger.info("oversized upload from user %s: %s", user_id, exc)
        await s3_media.delete_upload(key)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "That file is too large.") from exc
    except s3_media.MediaError as exc:
        logger.warning("could not read upload %s: %s", key, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not read the uploaded image.") from exc
    if data is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "No uploaded image found; upload it first.")

    if moderate and settings.MEDIA_MODERATION:
        try:
            verdict = await s3_media.moderate(data)
        except s3_media.MediaError as exc:
            logger.warning("moderation failed for %s: %s", key, exc)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not check that image.") from exc
        if verdict == "rejected":
            await s3_media.delete_upload(key)
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "That image was rejected by content moderation.")

    try:
        result: RenditionSet = await asyncio.to_thread(generate, data, role)
    except ImageRejected as exc:
        await s3_media.delete_upload(key)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    version = s3_media.next_version(current_url)
    try:
        url = await s3_media.store_renditions(prefix, version, result)
        if role not in DERIVED_ROLES:
            content_type = _CONTENT_TYPES.get(result.source_format, "application/octet-stream")
            await s3_media.store_original(prefix, version, data, content_type)
    except s3_media.MediaError as exc:
        logger.warning("could not store %s v%d: %s", prefix, version, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not store the image.") from exc

    await s3_media.delete_upload(key)
    return ConfirmedMedia(url=url, version=version, width=result.width,
                          height=result.height, colors=result.colors)

async def confirm_audio(*, prefix: str, user_id: int, token: str) -> str:
    """Read a voice message back, check it's an MP4/M4A file, store it as is. Returns its URL.
    DM-only, so not scanned (reportable like other DM media)."""
    check_token(token)
    key = s3_media.upload_key(user_id, token)
    try:
        data = await s3_media.read_upload(key, max_bytes=settings.MEDIA_MAX_AUDIO_BYTES)
    except s3_media.UploadTooLarge as exc:
        await s3_media.delete_upload(key)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That recording is too large.") from exc
    except s3_media.MediaError as exc:
        logger.warning("could not read upload %s: %s", key, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not read the recording.") from exc
    if data is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No recording found; upload it first.")
    # Every MP4-family file has an "ftyp" box straight after its 4-byte size.
    if len(data) < 12 or data[4:8] != b"ftyp":
        await s3_media.delete_upload(key)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That isn't an audio recording.")
    try:
        url = await s3_media.store_audio(prefix, data)
    except s3_media.MediaError as exc:
        logger.warning("could not store voice message %s: %s", prefix, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not store the recording.") from exc
    await s3_media.delete_upload(key)
    return url


class RemoteFetchError(Exception):
    """Transient failure fetching a remote source image; the caller should retry."""


async def ingest_remote(
    *,
    role: str,
    prefix: str,
    source_url: str,
    current_url: str | None,
    timeout: float = 30.0,
) -> ConfirmedMedia | None:
    """Fetch a third-party image (Cover Art Archive, Apple Music) and store its renditions.

    Cloudinary used to fetch these itself, so this download is new work on our side. Returns
    None on a terminal miss (404 / unusable bytes) and raises RemoteFetchError on something
    worth retrying, matching what the enrichment tasks already expect.
    """
    if not s3_media.configured():
        logger.debug("media storage not configured; skipping %s", prefix)
        return None

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        try:
            response = await client.get(source_url)
        except httpx.RequestError as exc:
            raise RemoteFetchError(f"network error fetching {source_url}: {exc}") from exc

    if response.status_code == 404:
        return None
    if response.status_code == 429 or response.status_code >= 500:
        raise RemoteFetchError(f"HTTP {response.status_code} fetching {source_url}")
    if not response.is_success:
        logger.warning("fetch %s -> HTTP %d", source_url, response.status_code)
        return None

    data = response.content
    if len(data) > settings.MEDIA_MAX_UPLOAD_BYTES:
        logger.warning("remote image %s is %d bytes; skipping", source_url, len(data))
        return None

    try:
        result: RenditionSet = await asyncio.to_thread(generate, data, role)
    except ImageRejected as exc:
        logger.warning("remote image %s rejected: %s", source_url, exc)
        return None

    version = s3_media.next_version(current_url)
    try:
        url = await s3_media.store_renditions(prefix, version, result)
        if role not in DERIVED_ROLES:
            await s3_media.store_original(prefix, version, data, "image/jpeg")
    except s3_media.MediaError as exc:
        raise RemoteFetchError(f"could not store {prefix}: {exc}") from exc

    return ConfirmedMedia(url=url, version=version, width=result.width,
                          height=result.height, colors=result.colors)


async def start_video(*, prefix: str, user_id: int, token: str) -> str:
    """Queue a posted video for transcode and return the URL its MP4 will land at.

    Deliberately optimistic, matching what the Cloudinary path already did: the post is
    created now and the clip appears when the job finishes. Moderation happens on the captured
    frames afterwards, and a rejection takes the post down the same way a report does.
    """
    check_token(token)
    if token.startswith("sha:"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That upload token isn't valid.")
    key = s3_media.upload_key(user_id, token)
    try:
        size_ok = await s3_media.upload_exists(key, max_bytes=settings.MEDIA_MAX_VIDEO_BYTES)
    except s3_media.MediaError as exc:
        logger.warning("could not stat video upload %s: %s", key, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not read the uploaded video.") from exc
    if size_ok is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No uploaded video found.")
    if not size_ok:
        await s3_media.delete_upload(key)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "That video is too large.")

    version = 1
    try:
        job_id = await mediaconvert.submit(
            key, f"{prefix}/v{version}", float(settings.POST_VIDEO_MAX_SECONDS)
        )
    except mediaconvert.MediaConvertError as exc:
        logger.warning("mediaconvert submit failed for %s: %s", prefix, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not process that video.") from exc

    # A blocking SQS call: off the event loop, but awaited, because a clip whose finalize
    # task never queues stays "processing" forever.
    await asyncio.to_thread(video_tasks.enqueue_finalize, job_id, prefix, version, user_id)
    # Empty until the transcode lands: MediaConvert composes the output name from the input
    # basename, so the real key is read off the bucket rather than guessed.
    return ""
