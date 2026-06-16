"""Cache-Control helpers for CDN (Cloudflare) caching.

Detail + list endpoints are unauthenticated and public, so the edge can cache them.
Each paginated page (a distinct ?limit&offset URL) is its own cache entry, so a "see
more" request only ever reads one page from the DB. User-specific endpoints opt out.
"""
from __future__ import annotations

from fastapi import Response

# browser TTL / shared (CDN) TTL, in seconds
PUBLIC_MAX_AGE = 60
PUBLIC_S_MAXAGE = 300


def cache_public(max_age: int = PUBLIC_MAX_AGE, s_maxage: int = PUBLIC_S_MAXAGE):
    """Dependency that marks a response publicly cacheable for the given TTLs."""
    def _set(response: Response) -> None:
        response.headers["Cache-Control"] = (
            f"public, max-age={max_age}, s-maxage={s_maxage}"
        )
    return _set


def cache_private(response: Response) -> None:
    """Dependency for per-user responses: never cache at the edge or browser."""
    response.headers["Cache-Control"] = "private, no-store"
