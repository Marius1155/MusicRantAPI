"""Signed Cloudinary uploads for user profile/banner images.

The client uploads the binary straight to Cloudinary with a signature we mint;
we then read the asset back via the Admin API for the real secure_url + palette.
Public IDs are deterministic per user, so re-uploads overwrite in place.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_UPLOAD_URL = "https://api.cloudinary.com/v1_1/{cloud}/image/upload"
_DESTROY_URL = "https://api.cloudinary.com/v1_1/{cloud}/image/destroy"
_RESOURCE_URL = "https://api.cloudinary.com/v1_1/{cloud}/resources/image/upload/{public_id}"
# resource_type-parameterized variants (image | video) for post media
_UPLOAD_URL_RT = "https://api.cloudinary.com/v1_1/{cloud}/{rt}/upload"
_DESTROY_URL_RT = "https://api.cloudinary.com/v1_1/{cloud}/{rt}/destroy"
_RESOURCE_URL_RT = "https://api.cloudinary.com/v1_1/{cloud}/resources/{rt}/upload/{public_id}"


class CloudinaryError(Exception):
    """Cloudinary call failed (network / 5xx / unexpected response)."""


def public_id_for(kind: str, user_id: int) -> str:
    """kind is 'profile' or 'banner'."""
    return f"{settings.USER_UPLOAD_FOLDER}/{kind}_u_{user_id}"


def public_id_for_cover(project_id: int, user_id: int, token: str) -> str:
    """Unique per upload (random token) - a user can submit several covers per project."""
    return f"{settings.COVER_UPLOAD_FOLDER}/p{project_id}_u{user_id}_{token}"


def public_id_for_event(entity: str, entity_id: int) -> str:
    """entity is 'event' or 'series'. Deterministic so a re-upload overwrites in place."""
    return f"{settings.EVENT_UPLOAD_FOLDER}/{entity}_{entity_id}"


def public_id_for_conversation(conv_id: int) -> str:
    """Group-chat picture. Deterministic so a re-upload overwrites in place."""
    return f"{settings.MESSAGE_UPLOAD_FOLDER}/conversation_{conv_id}"


def _sign(params: dict[str, str]) -> str:
    to_sign = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    return hashlib.sha1((to_sign + settings.CLOUDINARY_API_SECRET).encode()).hexdigest()


def build_upload_signature(kind: str, user_id: int) -> dict:
    """Signed-upload params for a user's profile/banner image."""
    return build_signed_upload(public_id_for(kind, user_id))


def build_signed_upload(public_id: str) -> dict:
    """Params the client posts to Cloudinary's upload endpoint for a signed upload."""
    if not settings.CLOUDINARY_CLOUD_NAME:
        raise CloudinaryError("Cloudinary is not configured")
    timestamp = int(time.time())
    # Only the params Cloudinary signs (not api_key/file) go into the signature.
    signed = {
        "public_id": public_id,
        "overwrite": "true",
        "invalidate": "true",
        "timestamp": str(timestamp),
    }
    # Moderation is part of the signature so the client can't strip it.
    if settings.IMAGE_MODERATION:
        signed["moderation"] = settings.IMAGE_MODERATION
    signature = _sign(signed)
    params = {
        "cloud_name": settings.CLOUDINARY_CLOUD_NAME,
        "api_key": settings.CLOUDINARY_API_KEY,
        "upload_url": _UPLOAD_URL.format(cloud=settings.CLOUDINARY_CLOUD_NAME),
        "public_id": public_id,
        "overwrite": True,
        "invalidate": True,
        "timestamp": timestamp,
        "signature": signature,
    }
    if settings.IMAGE_MODERATION:
        params["moderation"] = settings.IMAGE_MODERATION
    return params


def _moderation_status(data: dict) -> str | None:
    """Collapse Cloudinary's moderation array to one status, or None if unmoderated."""
    entries = data.get("moderation") or []
    if not entries:
        return None
    statuses = {e.get("status") for e in entries if isinstance(e, dict)}
    if "rejected" in statuses:
        return "rejected"
    if "pending" in statuses:
        return "pending"
    return "approved"


async def fetch_image(public_id: str) -> tuple[str, list[list], str | None] | None:
    """Read an uploaded asset back via the Admin API.

    Returns (secure_url, colors, moderation_status), or None if the asset is gone.
    moderation_status is "approved"/"rejected"/"pending", or None when off.
    """
    if not settings.CLOUDINARY_CLOUD_NAME:
        raise CloudinaryError("Cloudinary is not configured")
    url = _RESOURCE_URL.format(cloud=settings.CLOUDINARY_CLOUD_NAME, public_id=public_id)
    auth = (settings.CLOUDINARY_API_KEY, settings.CLOUDINARY_API_SECRET)
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.get(
                url, params={"colors": "true", "moderations": "true"}, auth=auth
            )
        except httpx.RequestError as exc:
            raise CloudinaryError(f"network error: {exc}") from exc
    if resp.status_code == 404:
        return None  # client said it uploaded but the asset isn't there
    if not resp.is_success:
        raise CloudinaryError(f"Admin API HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    secure_url = data.get("secure_url", "")
    if not secure_url:
        raise CloudinaryError("Admin API response missing secure_url")
    return secure_url, data.get("colors", []), _moderation_status(data)


async def upload_remote_image(source_url: str, public_id: str) -> tuple[str, list[list]] | None:
    """Server-side signed upload where Cloudinary fetches `source_url` directly (no bytes
    through our API). Deterministic public_id, so a refresh overwrites in place.

    Returns (secure_url, colors) on success, None on a terminal miss (404/4xx), and raises
    CloudinaryError on a transient failure (network / 429 / 5xx) so the caller can retry.
    """
    if not settings.CLOUDINARY_CLOUD_NAME:
        return None
    signed = {
        "colors": "true",
        "public_id": public_id,
        "overwrite": "true",
        "invalidate": "true",
        "timestamp": str(int(time.time())),
    }
    form = {
        **signed,
        "file": source_url,
        "api_key": settings.CLOUDINARY_API_KEY,
        "signature": _sign(signed),
    }
    url = _UPLOAD_URL.format(cloud=settings.CLOUDINARY_CLOUD_NAME)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        try:
            resp = await client.post(url, data=form)
        except httpx.RequestError as exc:
            raise CloudinaryError(f"network error uploading {public_id}: {exc}") from exc
    if resp.status_code == 404:
        return None
    if resp.status_code == 429 or resp.status_code >= 500:
        raise CloudinaryError(f"HTTP {resp.status_code} uploading {public_id}")
    if not resp.is_success:
        logger.warning("Cloudinary upload %s -> HTTP %d: %.200s", public_id, resp.status_code, resp.text)
        return None
    data = resp.json()
    secure_url = data.get("secure_url", "")
    if not secure_url:
        logger.warning("Cloudinary upload %s missing secure_url", public_id)
        return None
    return secure_url, data.get("colors", [])


async def destroy_image(public_id: str) -> None:
    """Delete an asset (best-effort; logs but doesn't raise on failure)."""
    if not settings.CLOUDINARY_CLOUD_NAME:
        return
    timestamp = str(int(time.time()))
    signature = _sign({"public_id": public_id, "timestamp": timestamp})
    form = {
        "public_id": public_id,
        "timestamp": timestamp,
        "api_key": settings.CLOUDINARY_API_KEY,
        "signature": signature,
    }
    url = _DESTROY_URL.format(cloud=settings.CLOUDINARY_CLOUD_NAME)
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.post(url, data=form)
            if not resp.is_success:
                logger.warning("Cloudinary destroy %s -> HTTP %d", public_id, resp.status_code)
        except httpx.RequestError as exc:
            logger.warning("Cloudinary destroy %s network error: %s", public_id, exc)


# Post media (image + video, with an incoming transform that compresses the stored master)

def public_id_for_post(user_id: int, token: str) -> str:
    """Unique per upload (random token); a post can carry several photos."""
    return f"{settings.POST_UPLOAD_FOLDER}/u{user_id}_{token}"


def _media_transformation(resource_type: str) -> str:
    """Incoming transform applied at upload so Cloudinary stores a compressed master."""
    if resource_type == "video":
        return f"c_limit,w_{settings.POST_VIDEO_MAX_DIM},q_auto"
    return f"c_limit,w_{settings.POST_IMAGE_MAX_DIM},q_auto:good"


def _media_moderation(resource_type: str) -> str:
    return settings.VIDEO_MODERATION if resource_type == "video" else settings.IMAGE_MODERATION


def build_signed_media_upload(public_id: str, resource_type: str, *, with_moderation: bool = True) -> dict:
    """Signed params for a photo/video upload. Moderation + transformation are signed so the
    client can't strip the NSFW check or the compression. DM media passes with_moderation=False
    (private messages aren't moderated, only reportable)."""
    if not settings.CLOUDINARY_CLOUD_NAME:
        raise CloudinaryError("Cloudinary is not configured")
    timestamp = int(time.time())
    transformation = _media_transformation(resource_type)
    signed = {
        "public_id": public_id,
        "overwrite": "true",
        "invalidate": "true",
        "timestamp": str(timestamp),
        "transformation": transformation,
    }
    moderation = _media_moderation(resource_type) if with_moderation else ""
    if moderation:
        signed["moderation"] = moderation
    params = {
        "cloud_name": settings.CLOUDINARY_CLOUD_NAME,
        "api_key": settings.CLOUDINARY_API_KEY,
        "upload_url": _UPLOAD_URL_RT.format(cloud=settings.CLOUDINARY_CLOUD_NAME, rt=resource_type),
        "resource_type": resource_type,
        "public_id": public_id,
        "overwrite": True,
        "invalidate": True,
        "timestamp": timestamp,
        "transformation": transformation,
        "signature": _sign(signed),
    }
    if moderation:
        params["moderation"] = moderation
    return params


async def fetch_media(public_id: str, resource_type: str):
    """Read a post media asset back. Returns (secure_url, width, height, duration, moderation)
    or None if the asset is gone. duration is seconds (videos) else None."""
    if not settings.CLOUDINARY_CLOUD_NAME:
        raise CloudinaryError("Cloudinary is not configured")
    url = _RESOURCE_URL_RT.format(
        cloud=settings.CLOUDINARY_CLOUD_NAME, rt=resource_type, public_id=public_id
    )
    auth = (settings.CLOUDINARY_API_KEY, settings.CLOUDINARY_API_SECRET)
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.get(url, params={"moderations": "true"}, auth=auth)
        except httpx.RequestError as exc:
            raise CloudinaryError(f"network error: {exc}") from exc
    if resp.status_code == 404:
        return None
    if not resp.is_success:
        raise CloudinaryError(f"Admin API HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    secure_url = data.get("secure_url", "")
    if not secure_url:
        raise CloudinaryError("Admin API response missing secure_url")
    duration = data.get("duration")
    return secure_url, int(data.get("width") or 0), int(data.get("height") or 0), duration, _moderation_status(data)


async def destroy_media(public_id: str, resource_type: str) -> None:
    """Delete a post media asset (best-effort)."""
    if not settings.CLOUDINARY_CLOUD_NAME:
        return
    timestamp = str(int(time.time()))
    signature = _sign({"public_id": public_id, "timestamp": timestamp})
    form = {
        "public_id": public_id,
        "timestamp": timestamp,
        "api_key": settings.CLOUDINARY_API_KEY,
        "signature": signature,
    }
    url = _DESTROY_URL_RT.format(cloud=settings.CLOUDINARY_CLOUD_NAME, rt=resource_type)
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            resp = await client.post(url, data=form)
            if not resp.is_success:
                logger.warning("Cloudinary destroy %s (%s) -> HTTP %d", public_id, resource_type, resp.status_code)
        except httpx.RequestError as exc:
            logger.warning("Cloudinary destroy %s network error: %s", public_id, exc)


def verify_notification_signature(body: str, timestamp: str, signature: str) -> bool:
    """Verify a Cloudinary webhook: sha1(body + timestamp + api_secret), constant-time."""
    if not settings.CLOUDINARY_API_SECRET or not signature:
        return False
    expected = hashlib.sha1(f"{body}{timestamp}{settings.CLOUDINARY_API_SECRET}".encode()).hexdigest()
    return hmac.compare_digest(expected, signature)
