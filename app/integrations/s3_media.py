"""S3 + CloudFront media storage: presigned uploads in, renditions out.

Replaces cloudinary_uploads.py. Two buckets: clients PUT into the uploads bucket (quarantine,
24h lifecycle, never served), and only this module writes into the media bucket that
CloudFront fronts. Nothing a client sent is publicly reachable before confirm has validated,
moderated and re-encoded it.

Keys carry the version and the ceiling rendition, so a stored URL is self-describing and
objects are immutable:  covers/rg_{mbid}/v3/w1024.webp   (see MEDIA_S3_PLAN.md 3.3)

boto3 is synchronous. Every call here is wrapped in asyncio.to_thread - a blocking AWS call
on the event loop is what previously hung catalog reads through the SQS producer.
"""
from __future__ import annotations

import asyncio
import logging
import re

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings
from app.services.renditions import Rendition, RenditionSet

logger = logging.getLogger(__name__)

_s3 = None
_rekognition = None

IMAGE_CONTENT_TYPES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/heic", "image/heif",
})
VIDEO_CONTENT_TYPES = frozenset({"video/mp4", "video/quicktime"})
AUDIO_CONTENT_TYPES = frozenset({"audio/mp4", "audio/m4a", "audio/x-m4a", "audio/aac"})

# The Darwin/iOS Ktor engine has already cost us one upload mechanism (it drops multipart
# text parts, hence the base64 workaround in CloudinaryUploader.kt). Signing Content-Length
# would enforce the declared size at S3 itself, but only if Ktor sends it verbatim on both
# platforms. Until that is verified against real S3, the declared size is checked at mint and
# the true size is enforced at confirm, where the bytes are in hand and nothing is public yet.
SIGN_CONTENT_LENGTH = False

_URL_RE = re.compile(r"^https://[^/]+/(?P<prefix>.+)/v(?P<version>\d+)/w(?P<ceiling>\d+)\.webp$")


class MediaError(Exception):
    """Storage call failed, or the request was not something we will store."""


def _client():
    global _s3
    if _s3 is None:
        _s3 = boto3.client(
            "s3",
            region_name=settings.AWS_REGION,
            config=Config(
                signature_version="s3v4",
                # Without this, boto3's "auto" addressing signs presigned URLs against the
                # legacy global host (bucket.s3.amazonaws.com) even though the client endpoint
                # is regional. S3 answers those with a 307 to the regional host, and a redirect
                # is fatal for a presigned PUT: the signature is bound to the host and the
                # client will not replay the body.
                s3={"addressing_style": "virtual"},
                retries={"max_attempts": 3},
            ),
        )
    return _s3


def _rek():
    global _rekognition
    if _rekognition is None:
        _rekognition = boto3.client("rekognition", region_name=settings.AWS_REGION)
    return _rekognition


def configured() -> bool:
    return bool(settings.S3_MEDIA_BUCKET and settings.MEDIA_CDN_DOMAIN)


# Key builders. The prefix identifies the subject; version and rendition are appended.

def upload_key(user_id: int, token: str) -> str:
    return f"uploads/{user_id}/{token}"


def cover_prefix(release_group_mbid: str) -> str:
    return f"covers/rg_{release_group_mbid}"


def submitted_cover_prefix(project_id: int, user_id: int, token: str) -> str:
    return f"covers/submitted/p{project_id}_u{user_id}_{token}"


def avatar_prefix(user_id: int) -> str:
    return f"users/{user_id}/profile"


def banner_prefix(user_id: int) -> str:
    return f"users/{user_id}/banner"


def design_image_prefix(user_id: int, token: str) -> str:
    """An image used by a DEAFENING profile design (a background, a pattern fill...)."""
    return f"users/{user_id}/design/{token}"


def artist_prefix(artist_id: int) -> str:
    return f"artists/{artist_id}"


def post_prefix(user_id: int, token: str) -> str:
    return f"posts/{user_id}/{token}"


def dm_prefix(conversation_id: int, token: str) -> str:
    return f"dm/{conversation_id}/{token}"


def dm_content_prefix(user_id: int, digest: str) -> str:
    """Content-addressed, so the same file sent again lands on the same object instead of a
    duplicate. Scoped to the sender: a shared namespace would let anyone test whether a given
    file exists on the platform by uploading it and watching for a dedup hit."""
    return f"dm/u{user_id}/{digest[:40]}"


async def stored_dimensions(prefix: str, version: int) -> tuple[int, int]:
    """Read the ceiling rendition back for its real dimensions; a reused asset still has to
    report them, since the client sizes the bubble from them."""
    url = await prefix_exists(prefix, version)
    if url is None or not url.endswith(".webp"):
        return 0, 0
    key = url.split(f"{settings.MEDIA_CDN_DOMAIN}/", 1)[-1]
    data = await read_media(key)
    if data is None:
        return 0, 0
    from PIL import Image
    import io

    with Image.open(io.BytesIO(data)) as image:
        return image.size


async def prefix_exists(prefix: str, version: int) -> str | None:
    """URL of the ceiling rendition already stored under this prefix, if any."""
    keys = await list_keys(f"{prefix}/v{version}/")
    widths = []
    for key in keys:
        name = key.rsplit("/", 1)[-1]
        if name.startswith("w") and name.endswith(".webp"):
            try:
                widths.append(int(name[1:-5]))
            except ValueError:
                continue
    if widths:
        return media_url(prefix, version, max(widths))
    mp4 = next((k for k in sorted(keys) if k.endswith(".mp4")), None)
    return cdn_url(mp4) if mp4 else None


def conversation_prefix(conversation_id: int) -> str:
    return f"conversations/{conversation_id}/picture"


def conversation_theme_prefix(conversation_id: int) -> str:
    return f"conversations/{conversation_id}/theme"


def event_prefix(entity: str, entity_id: int) -> str:
    return f"events/{entity}_{entity_id}"


def poster_prefix(video_prefix: str) -> str:
    return f"{video_prefix}/poster"


# Prefix -> role, so the regenerate-on-miss path can work out which rungs are legal for a key
# it was handed. Order matters: the more specific patterns come first.
def role_for_prefix(prefix: str) -> str | None:
    if prefix.endswith("/poster"):
        return "poster"
    if prefix.startswith("covers/"):
        return "cover"
    if prefix.startswith("artists/"):
        return "artist"
    if prefix.startswith("users/"):
        if prefix.endswith("/profile"):
            return "avatar"
        if prefix.endswith("/banner"):
            return "banner"
        if "/design/" in prefix:
            return "banner"  # full-width backgrounds need the banner's large rungs
        return None
    if prefix.startswith("posts/"):
        return "post"
    if prefix.startswith("dm/"):
        return "dm"
    if prefix.startswith("conversations/"):
        # A chat background fills the screen, so it gets the banner's large rungs.
        return "banner" if prefix.endswith("/theme") else "avatar"
    if prefix.startswith("events/"):
        return "event"
    return None


def rendition_key(prefix: str, version: int, width: int) -> str:
    return f"{prefix}/v{version}/w{width}.webp"


def original_key(prefix: str, version: int, extension: str) -> str:
    return f"_orig/{prefix}/v{version}/orig.{extension.lstrip('.')}"


def cdn_url(key: str) -> str:
    return f"https://{settings.MEDIA_CDN_DOMAIN}/{key}"


def frames_prefix(prefix: str, version: int) -> str:
    return f"{prefix}/v{version}/frames/"


def media_url(prefix: str, version: int, ceiling: int) -> str:
    return f"https://{settings.MEDIA_CDN_DOMAIN}/{rendition_key(prefix, version, ceiling)}"


def parse_media_url(url: str | None) -> tuple[str, int, int] | None:
    """(prefix, version, ceiling) for one of our URLs, else None."""
    if not url:
        return None
    match = _URL_RE.match(url)
    if match is None:
        return None
    return match["prefix"], int(match["version"]), int(match["ceiling"])


def next_version(current_url: str | None) -> int:
    """Re-upload writes a new version rather than overwriting: objects stay immutable, so
    CloudFront never needs invalidating."""
    parsed = parse_media_url(current_url)
    return parsed[1] + 1 if parsed else 1


def validate_upload(content_type: str, size: int, *, video: bool = False, audio: bool = False) -> None:
    allowed = AUDIO_CONTENT_TYPES if audio else VIDEO_CONTENT_TYPES if video else IMAGE_CONTENT_TYPES
    if content_type not in allowed:
        raise MediaError(f"unsupported content type {content_type!r}")
    limit = (settings.MEDIA_MAX_AUDIO_BYTES if audio
             else settings.MEDIA_MAX_VIDEO_BYTES if video else settings.MEDIA_MAX_UPLOAD_BYTES)
    if size <= 0 or size > limit:
        raise MediaError(f"size {size} outside 1..{limit}")


async def build_upload_url(
    key: str, content_type: str, size: int, *, video: bool = False, audio: bool = False,
) -> dict:
    """Presigned PUT the client sends raw bytes to. No form fields, so the Darwin engine's
    multipart bug cannot apply."""
    if not settings.S3_UPLOADS_BUCKET:
        raise MediaError("media uploads are not configured")
    validate_upload(content_type, size, video=video, audio=audio)
    params = {
        "Bucket": settings.S3_UPLOADS_BUCKET,
        "Key": key,
        "ContentType": content_type,
    }
    if SIGN_CONTENT_LENGTH:
        params["ContentLength"] = size
    try:
        url = await asyncio.to_thread(
            _client().generate_presigned_url,
            "put_object",
            Params=params,
            ExpiresIn=settings.MEDIA_UPLOAD_URL_TTL_SEC,
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"could not sign upload: {exc}") from exc
    headers = {"Content-Type": content_type}
    return {"upload_url": url, "key": key, "headers": headers, "expires_in": settings.MEDIA_UPLOAD_URL_TTL_SEC}


class UploadTooLarge(MediaError):
    """The object in the bucket is bigger than we agreed to accept."""


async def read_upload(key: str, *, max_bytes: int | None = None) -> bytes | None:
    """Read back what the client uploaded. None if it is not there.

    The size declared when the URL was minted is not binding - a presigned PUT does not
    enforce it - so the real check happens here, against what S3 says is actually in the
    bucket, before the body is pulled into memory.
    """
    try:
        obj = await asyncio.to_thread(
            _client().get_object, Bucket=settings.S3_UPLOADS_BUCKET, Key=key
        )
        actual = int(obj.get("ContentLength") or 0)
        if max_bytes is not None and actual > max_bytes:
            raise UploadTooLarge(f"uploaded {actual} bytes, limit is {max_bytes}")
        return await asyncio.to_thread(obj["Body"].read)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise MediaError(f"could not read upload {key}: {exc}") from exc
    except BotoCoreError as exc:
        raise MediaError(f"could not read upload {key}: {exc}") from exc


async def upload_exists(key: str, *, max_bytes: int) -> bool | None:
    """None when the object is missing, else whether it is within the limit. Used for video,
    where the bytes are never pulled into the API at all."""
    try:
        head = await asyncio.to_thread(
            _client().head_object, Bucket=settings.S3_UPLOADS_BUCKET, Key=key
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise MediaError(f"could not stat {key}: {exc}") from exc
    except BotoCoreError as exc:
        raise MediaError(f"could not stat {key}: {exc}") from exc
    return int(head.get("ContentLength") or 0) <= max_bytes


async def list_keys(prefix: str) -> list[str]:
    """Object keys under a media-bucket prefix."""
    try:
        response = await asyncio.to_thread(
            _client().list_objects_v2, Bucket=settings.S3_MEDIA_BUCKET, Prefix=prefix
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"could not list {prefix}: {exc}") from exc
    return [obj["Key"] for obj in response.get("Contents", [])]


async def finalize_object(key: str, content_type: str) -> None:
    """Stamp an object MediaConvert wrote with our content type and cache headers.

    MediaConvert sets a sensible content type but no Cache-Control, and every other object we
    serve is immutable. A copy onto itself with REPLACE is the only way to change metadata.
    """
    try:
        await asyncio.to_thread(
            _client().copy_object,
            Bucket=settings.S3_MEDIA_BUCKET,
            Key=key,
            CopySource={"Bucket": settings.S3_MEDIA_BUCKET, "Key": key},
            MetadataDirective="REPLACE",
            ContentType=content_type,
            CacheControl="public, max-age=31536000, immutable",
        )
    except (BotoCoreError, ClientError) as exc:
        logger.warning("could not set headers on %s: %s", key, exc)


async def read_media(key: str) -> bytes | None:
    """Read an object back out of the served bucket (frames, for moderation)."""
    try:
        obj = await asyncio.to_thread(
            _client().get_object, Bucket=settings.S3_MEDIA_BUCKET, Key=key
        )
        return await asyncio.to_thread(obj["Body"].read)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise MediaError(f"could not read {key}: {exc}") from exc
    except BotoCoreError as exc:
        raise MediaError(f"could not read {key}: {exc}") from exc


async def _put(bucket: str, key: str, data: bytes, content_type: str, cache: str | None) -> None:
    extra = {"CacheControl": cache} if cache else {}
    try:
        await asyncio.to_thread(
            _client().put_object,
            Bucket=bucket, Key=key, Body=data, ContentType=content_type, **extra,
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"could not write {key}: {exc}") from exc


async def store_renditions(prefix: str, version: int, result: RenditionSet) -> str:
    """Write every rendition and return the URL of the ceiling one, which is what we store."""
    await asyncio.gather(*(
        _put(settings.S3_MEDIA_BUCKET, rendition_key(prefix, version, r.width), r.data,
             "image/webp", "public, max-age=31536000, immutable")
        for r in result.renditions
    ))
    return media_url(prefix, version, result.ceiling)


async def store_audio(prefix: str, data: bytes) -> str:
    """A voice message, stored as sent (it's already small AAC). Returns its URL."""
    key = f"{prefix}/v1/voice.m4a"
    await _put(settings.S3_MEDIA_BUCKET, key, data, "audio/mp4", "public, max-age=31536000, immutable")
    return f"https://{settings.MEDIA_CDN_DOMAIN}/{key}"


async def store_original(prefix: str, version: int, data: bytes, content_type: str) -> None:
    """Keep the master for roles we cannot re-derive. Lifecycle moves it to Deep Archive."""
    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
                 "image/heic": "heic", "image/heif": "heif"}.get(content_type, "bin")
    await _put(settings.S3_MEDIA_BUCKET, original_key(prefix, version, extension), data,
               content_type, None)


async def store_rendition(prefix: str, version: int, rendition: Rendition) -> None:
    """One rendition, for the regenerate-on-miss path."""
    await _put(settings.S3_MEDIA_BUCKET, rendition_key(prefix, version, rendition.width),
               rendition.data, "image/webp", "public, max-age=31536000, immutable")


async def largest_existing(prefix: str, version: int) -> tuple[int, bytes] | None:
    """Biggest rendition already stored for this version, to regenerate a smaller one from.

    Downscaling from the ceiling rather than the original keeps the regenerate path off the
    Glacier-bound originals, which is the whole reason the ceiling is worth storing.
    """
    listing = f"{prefix}/v{version}/"
    try:
        response = await asyncio.to_thread(
            _client().list_objects_v2, Bucket=settings.S3_MEDIA_BUCKET, Prefix=listing
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"could not list {listing}: {exc}") from exc

    widths = []
    for obj in response.get("Contents", []):
        name = obj["Key"].rsplit("/", 1)[-1]
        if name.startswith("w") and name.endswith(".webp"):
            try:
                widths.append(int(name[1:-5]))
            except ValueError:
                continue
    if not widths:
        return None
    best = max(widths)
    try:
        obj = await asyncio.to_thread(
            _client().get_object,
            Bucket=settings.S3_MEDIA_BUCKET,
            Key=rendition_key(prefix, version, best),
        )
        return best, await asyncio.to_thread(obj["Body"].read)
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"could not read {prefix} v{version} w{best}: {exc}") from exc


async def delete_prefix(bucket: str, prefix: str) -> None:
    """Delete every object under a prefix. Best-effort: logs, never raises."""
    try:
        paginator = _client().get_paginator("list_objects_v2")
        pages = await asyncio.to_thread(
            lambda: [p for p in paginator.paginate(Bucket=bucket, Prefix=prefix)]
        )
        keys = [{"Key": o["Key"]} for page in pages for o in page.get("Contents", [])]
        for batch in (keys[i:i + 1000] for i in range(0, len(keys), 1000)):
            await asyncio.to_thread(
                _client().delete_objects, Bucket=bucket, Delete={"Objects": batch}
            )
    except (BotoCoreError, ClientError) as exc:
        logger.warning("could not delete prefix %s: %s", prefix, exc)


async def delete_media(prefix: str) -> None:
    """Remove an asset entirely: every version, every rendition, and the original."""
    await delete_prefix(settings.S3_MEDIA_BUCKET, f"{prefix}/")
    await delete_prefix(settings.S3_MEDIA_BUCKET, f"_orig/{prefix}/")


async def delete_upload(key: str) -> None:
    try:
        await asyncio.to_thread(
            _client().delete_object, Bucket=settings.S3_UPLOADS_BUCKET, Key=key
        )
    except (BotoCoreError, ClientError) as exc:
        logger.warning("could not delete upload %s: %s", key, exc)


async def moderate(data: bytes) -> str | None:
    """Synchronous NSFW check. Returns "rejected", "approved", or None when moderation is off.

    Replaces Cloudinary's async add-on: the verdict is known before anything is public, so
    there is no optimistic-publish path and no webhook.
    """
    if not settings.MEDIA_MODERATION:
        return None
    try:
        response = await asyncio.to_thread(
            _rek().detect_moderation_labels,
            Image={"Bytes": data},
            MinConfidence=settings.MEDIA_MODERATION_MIN_CONFIDENCE,
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaError(f"moderation call failed: {exc}") from exc
    labels = response.get("ModerationLabels") or []
    if labels:
        logger.info("moderation rejected: %s", [l.get("Name") for l in labels][:5])
        return "rejected"
    return "approved"
