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
import secrets
from dataclasses import dataclass

from fastapi import HTTPException, status

from app.core.config import settings
from app.integrations import s3_media
from app.services.renditions import DERIVED_ROLES, ImageRejected, RenditionSet, generate

logger = logging.getLogger(__name__)

_CONTENT_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp",
                  "HEIF": "image/heif", "MPO": "image/jpeg"}


@dataclass(frozen=True)
class UploadTicket:
    upload_url: str
    headers: dict[str, str]
    media_token: str
    expires_in: int


@dataclass(frozen=True)
class ConfirmedMedia:
    url: str            # the ceiling rendition; what gets stored on the row
    version: int
    width: int
    height: int
    colors: dict[str, str]


def _unavailable() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                         "Image uploads are not available right now.")


async def presign(user_id: int, content_type: str, size: int, *, video: bool = False) -> UploadTicket:
    """A one-shot URL the client PUTs raw bytes to. The token identifies it at confirm."""
    if not s3_media.configured():
        raise _unavailable()
    # Validate before signing so a rejection is cheap, and log it: a 422 the client cannot
    # explain is undiagnosable from the access log alone.
    try:
        s3_media.validate_upload(content_type, size, video=video)
    except s3_media.MediaError as exc:
        logger.info("upload refused for user %s: %s (declared %s, %d bytes)",
                    user_id, exc, content_type, size)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    token = secrets.token_urlsafe(16)
    try:
        signed = await s3_media.build_upload_url(
            s3_media.upload_key(user_id, token), content_type, size, video=video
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
