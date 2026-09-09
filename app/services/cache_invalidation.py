"""Purge a catalog object's cached detail from the edge when its vital data changes.

Detail endpoints are `cache_public` (browser 60s / Cloudflare 300s), so without this a cover
that just finished uploading, or a retitled album, keeps serving the stale version for up to
five minutes. Waiting out the TTL is fine for numbers that drift (star averages, review
counts); it is not fine for the things that make the page wrong.

**What counts as vital** is decided by the caller, not here: only call this from a write that
changed identity, artwork, or relationships. Rating and review-count writes deliberately do
not call it - those are allowed to be stale, and purging on every like would defeat the cache
entirely.

No Cloudflare credentials configured = a no-op, so local and test runs are unaffected.
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_PURGE_URL = "https://api.cloudflare.com/client/v4/zones/{zone}/purge_cache"

# content_type -> the public detail path that renders it. A change to one of these objects
# invalidates its own page; pages that merely *reference* it (an artist's album rail) ride
# their own TTL, which is the right trade: they show a name, not the whole record.
_DETAIL_PATHS: dict[str, str] = {
    "projects": "/projects/{id}",
    "songs": "/songs/{id}",
    "artists": "/artists/{id}",
    "music_videos": "/music-videos/{id}",
    "performance_videos": "/performances/{id}",
    "events": "/events/{id}",
    "event_series": "/event-series/{id}",
    "covers": "/covers/{id}",
}


def _urls(content_type: str, object_id: int) -> list[str]:
    path = _DETAIL_PATHS.get(content_type)
    if path is None:
        return []
    return [settings.API_BASE_URL.rstrip("/") + path.format(id=object_id)]


async def purge_object(content_type: str, object_id: int) -> bool:
    """Purge one object's cached detail. False when purging is off or the call failed.

    Never raises: a cache that stays warm a few minutes too long must not fail the write that
    triggered it.
    """
    if not (settings.CLOUDFLARE_ZONE_ID and settings.CLOUDFLARE_API_TOKEN):
        return False
    urls = _urls(content_type, object_id)
    if not urls:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                _PURGE_URL.format(zone=settings.CLOUDFLARE_ZONE_ID),
                headers={"Authorization": f"Bearer {settings.CLOUDFLARE_API_TOKEN}"},
                json={"files": urls},
            )
        if response.status_code >= 400:
            logger.warning("cloudflare purge failed (%s): %s", response.status_code, response.text[:200])
            return False
        return True
    except Exception:  # pragma: no cover - best-effort
        logger.warning("cloudflare purge errored for %s %s", content_type, object_id, exc_info=True)
        return False


def purge_object_soon(content_type: str, object_id: int) -> None:
    """Fire-and-forget [purge_object] from a request path, without holding up the response."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # no loop (sync worker); the caller should await purge_object instead
    task = loop.create_task(purge_object(content_type, object_id))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


# asyncio only weak-refs scheduled tasks; without this they can be GC'd mid-flight.
_pending: set[asyncio.Task] = set()
