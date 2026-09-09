"""Cache-Control helpers for CDN (Cloudflare) caching.

Detail + list endpoints are unauthenticated and public, so the edge can cache them.
Each paginated page (a distinct ?limit&offset URL) is its own cache entry, so a "see
more" request only ever reads one page from the DB. User-specific endpoints opt out.

For Cloudflare to actually cache these (origin headers alone are not enough):
1. A **Cache Rule** in the Cloudflare dashboard must mark the catalog paths
   eligible: match `http.request.uri.path` against the `cache_public` routes
   (`/projects/*`, `/artists/*`, `/events*`, `/event-series*`, `/music-videos/*`,
   `/performances/*`, `/covers/*`, `/browse`, `/search/*`, `/app-config`) with
   "Eligible for cache" + "Respect origin TTL". Cloudflare does not cache
   extensionless/JSON paths by default.
2. Requests must carry **no `Authorization` header** (Cloudflare bypasses cache for
   authed requests). The mobile client strips the bearer token on exactly these
   viewer-independent GETs (see HttpClientFactory.isCacheablePublicGet); keep the
   two lists in sync. Anything viewer-dependent stays authed + `cache_private`.
"""
from __future__ import annotations

from fastapi import Response

# browser TTL / shared (CDN) TTL, in seconds
PUBLIC_MAX_AGE = 60
PUBLIC_S_MAXAGE = 300


def cache_detail():
    """For catalog detail pages, which we purge from the edge when their vital data changes.

    `max-age=0` so the device always revalidates: iOS' NSURLSession keeps a default URLCache
    that honours max-age, so a 60s browser TTL meant a just-purged page still came back stale
    from the phone's own cache (Android's OkHttp engine has no cache configured, so it never
    had this problem). The edge TTL is unchanged - Cloudflare still absorbs the load, and
    services/cache_invalidation.py drops the entry the moment the object really changes.
    """
    return cache_public(max_age=0, s_maxage=PUBLIC_S_MAXAGE)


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
