"""Meilisearch: the catalog/user/post search index.

Postgres FTS collapses on the catalog. `ORDER BY ts_rank(...)` has to read every matching
row's tsvector from the heap because GIN doesn't store it, so a broad word like `taylor`
(32k matches) costs ~10s of I/O per table and the blended search unions seven of them;
`love` and `taylor` measured >30s on prod. The trigram typo-fallback is a separate ~16.8s
path over 27M songs. RUM (index-native ranking, the in-Postgres fix) isn't available on
RDS, and every managed engine is $200-12,000/mo at this doc count - hence a self-hosted
Meilisearch, which is disk-backed (LMDB) so RAM is a latency knob rather than a hard cap.

Unset MEILISEARCH_URL = disabled, so dev and tests need no service. httpx rather than the
Meilisearch SDK: we use a handful of REST endpoints, httpx is already a dependency, and it
matches how every other integration here is written.

Three indexes, not one. They are never blended with each other, they rank on different
tiebreakers, and - the deciding reason - they have completely different deletion rules.
Catalog docs are a derived cache of public data. User and post docs carry personal data
and user content, so they must leave the index when the account or post is deleted;
keeping them separate means that deletion logic can never touch catalog docs.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Iterable

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

CATALOG_INDEX = "catalog"
USERS_INDEX = "users"
POSTS_INDEX = "posts"

# Meilisearch document ids accept [a-zA-Z0-9_-] only - no colon, which is why the catalog
# key is "songs-123" rather than the "songs:123" the rest of the codebase would suggest.
_DOC_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


class MeiliError(Exception):
    """Meilisearch was unreachable, timed out, or returned an error."""


def enabled() -> bool:
    """Off until a URL is configured, so dev and tests need no service."""
    return bool(settings.MEILISEARCH_URL)


# Index configuration

# Relevance first, popularity strictly as a tiebreaker. This is the explicit product
# requirement: `kim petras detour` must return that song on exactness/proximity, with
# popularity only separating hits that are already equally relevant - never overriding
# relevance, which is what a plain popularity sort would do.
_BASE_RANKING = ["words", "typo", "proximity", "attribute", "sort", "exactness"]

INDEX_SETTINGS: dict[str, dict[str, Any]] = {
    CATALOG_INDEX: {
        # Order matters: it drives the `attribute` ranking rule, so a title match
        # outranks an artist match for the same term.
        "searchableAttributes": ["title", "artists"],
        # dedup_key is here because Meilisearch rejects a `distinct` attribute that isn't
        # filterable ("cannot be used as distinct attribute"). It is never filtered on
        # directly - only content_type is - but the engine requires the declaration.
        "filterableAttributes": ["content_type", "dedup_key"],
        "rankingRules": [*_BASE_RANKING, "popularity_score:desc"],
    },
    USERS_INDEX: {
        # Exactly what Postgres FTS indexes today (auth._user_search_text). Deliberately
        # NOT bio: widening the searchable surface would change what a search exposes,
        # which is a product decision and not part of a storage migration.
        "searchableAttributes": ["username", "display_name"],
        "rankingRules": [*_BASE_RANKING, "followers_count:desc"],
    },
    POSTS_INDEX: {
        "searchableAttributes": ["text"],
        "rankingRules": [*_BASE_RANKING, "popularity_score:desc"],
    },
}


# Document building (pure - no network, no DB, so it is all unit-testable)

def catalog_doc_id(content_type: str, entity_id: int) -> str:
    return f"{content_type}-{entity_id}"


def normalise_dedup_key(
    content_type: str, title: str | None, primary_artist: str | None,
    work_mbid: str | None = None,
) -> str:
    """Collapse key for near-duplicate catalog rows.

    The catalog carries the same song many times over - Madonna has twelve "Vogue" rows
    across tours, edits and greatest-hits releases (the Various-Artists cleanup removed a
    different 3.6M rows, but not these). Grouping them lets Meilisearch return one.

    **The work is the key when we know it.** Title + artist alone cannot tell "the same song
    again" from "a different song with the same name", because both look identical on every
    field we store: Madonna's twelve Vogues and her two distinct "Forbidden Love"s (Bedtime
    Stories 1994, Confessions on a Dance Floor 2005) each carry different ISRCs, different
    lengths and different albums. Only the MusicBrainz work separates them - the Vogues are
    all recordings of one work, the Forbidden Loves are two works - which is why title+artist
    silently hid one of them from search. The work is prefixed so a work MBID can never
    collide with a folded title.

    Falls back to title + artist when the work is unknown (no MusicBrainz work link, or a
    medley linking several), which is the pre-work behaviour: over-collapsing, but never
    splitting one song into many.

    content_type is part of the key so a song and an album of the same name never collapse
    into each other - only rows of the same kind are candidates.
    """
    identity = f"work:{work_mbid.lower()}" if work_mbid else _fold(title)
    return "|".join([content_type, identity, _fold(primary_artist)])


def _fold(value: str | None) -> str:
    """Lowercase, strip accents, drop punctuation, squeeze whitespace.

    Accent folding matches what Postgres does today via immutable_unaccent, so
    "Beyoncé" and "Beyonce" produce the same key.
    """
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", stripped.lower()).split())


def build_catalog_doc(
    content_type: str, entity_id: int, title: str, artists: Iterable[str] = (), *,
    popularity_score: float = 0.0, work_mbid: str | None = None,
) -> dict[str, Any]:
    """One catalog row as an index document. artists is empty for types that have none.

    work_mbid only applies to songs; every other type passes None and dedupes on the title.
    """
    names = [a for a in artists if a]
    return {
        "id": catalog_doc_id(content_type, entity_id),
        "content_type": content_type,
        "entity_id": entity_id,
        "title": title or "",
        "artists": " ".join(names),
        "popularity_score": popularity_score or 0.0,
        "dedup_key": normalise_dedup_key(
            content_type, title, names[0] if names else None, work_mbid
        ),
    }


def build_user_doc(user) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username or "",
        "display_name": user.display_name or "",
        "followers_count": user.followers_count or 0,
    }


def build_post_doc(review) -> dict[str, Any]:
    """A post/review document. `text` is the already-built search_text, which folds in the
    author name, the reviewed object's title + artists and sub-rating topics/notes, and is
    already capped at SEARCH_TEXT_MAX - see services.ratings.build_review_search_text."""
    return {
        "id": review.id,
        "text": review.search_text or "",
        "popularity_score": review.popularity_score or 0.0,
    }


# Visibility predicates. One definition each, used by both the backfill and the
# write-through path, so the two can never drift into disagreeing about what is public.

def is_indexable_user(user) -> bool:
    """Active, verified, not soft-deleted.

    The verified requirement is deliberate. A signup flood creates real rows that are
    `is_active` and not deleted, so without it an attacker could fill search with junk
    profiles - the same attack the signup captcha exists to blunt. An unverified account is
    also provisional: it is pruned after UNVERIFIED_ACCOUNT_GRACE_HOURS, so indexing one
    means publishing a profile that will usually be deleted within two days.

    fts.search_users applies the same three conditions, so both backends agree and swapping
    the query path cannot quietly change who is findable.

    Suspended users are still indexed, matching the Postgres path. Hiding them is a separate
    product decision, not something to slip in here.
    """
    return bool(user.is_active) and bool(user.is_verified) and user.deleted_at is None


def is_indexable_post(review) -> bool:
    """Mirrors fts.search_posts: not deleted, not a superseded review, and has text to match.

    Tombstones (deleted but kept because they have replies) and reposts both carry an
    empty search_text, so the emptiness check covers them without naming them.
    """
    return not review.is_deleted and review.is_latest and bool(review.search_text)


# Client

def _client() -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {settings.MEILISEARCH_API_KEY}"} \
        if settings.MEILISEARCH_API_KEY else {}
    return httpx.AsyncClient(
        base_url=settings.MEILISEARCH_URL.rstrip("/"),
        headers=headers,
        timeout=settings.MEILISEARCH_TIMEOUT,
    )


async def _request(method: str, path: str, **kw) -> Any:
    if not enabled():
        raise MeiliError("Meilisearch is not configured.")
    try:
        async with _client() as client:
            resp = await client.request(method, path, **kw)
        resp.raise_for_status()
        return resp.json() if resp.content else None
    except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
        # Deliberately raised, not swallowed. The caller must NOT fall back to Postgres
        # FTS: that fallback is the >30s query this exists to replace, so under load it
        # would turn a search outage into a database outage.
        raise MeiliError(f"{method} {path} failed: {exc}") from exc


async def search(
    index: str, query: str, *, limit: int, offset: int = 0,
    content_type: str | None = None, distinct: str | None = None,
) -> list[dict[str, Any]]:
    """Run a search and return raw hits. Callers map hits to ids and hydrate from Postgres."""
    body: dict[str, Any] = {"q": query, "limit": limit, "offset": offset}
    if content_type:
        body["filter"] = f"content_type = {content_type}"
    if distinct:
        # Per-search rather than the index-level distinctAttribute, which is global and
        # would also dedupe the artist picker - collapsing genuinely different artists
        # who happen to share a name. Requires Meilisearch v1.12+.
        body["distinct"] = distinct
    payload = await _request("POST", f"/indexes/{index}/search", json=body)
    return (payload or {}).get("hits", [])


async def multi_search(queries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run several searches in one round trip; results come back in the order given.

    The blended music search needs one query per content_type rather than a single
    unfiltered one, so that no type can crowd the others off the page - see
    fts._blended_catalog_ids. Doing that as seven sequential requests would pay the
    round trip seven times.
    """
    payload = await _request("POST", "/multi-search", json={"queries": queries})
    return (payload or {}).get("results", [])


async def add_documents(index: str, docs: list[dict[str, Any]]) -> Any:
    """Upsert documents. Meilisearch queues the task and returns immediately."""
    if not docs:
        return None
    return await _request("POST", f"/indexes/{index}/documents", json=docs)


async def delete_document(index: str, doc_id: str | int) -> Any:
    """Remove one document. Used by the deletion paths, where a dropped call would leave
    deleted content searchable - so callers must retry this, not fire and forget."""
    return await _request("DELETE", f"/indexes/{index}/documents/{doc_id}")


async def delete_documents(index: str, doc_ids: list[str | int]) -> Any:
    """Remove many documents in one request.

    Needed because rows disappear in bulk, not one at a time: a song merge deletes the
    loser row, and the Various-Artists cleanup removed 3.6M songs at once. A document left
    behind for a deleted row is worse than a missing one - it ranks, then hydrates from
    Postgres to nothing, so the user sees a blank result.
    """
    if not doc_ids:
        return None
    return await _request("POST", f"/indexes/{index}/documents/delete-batch", json=doc_ids)


async def configure_index(index: str) -> Any:
    """Create the index if absent and apply its settings. Idempotent."""
    try:
        await _request("POST", "/indexes", json={"uid": index, "primaryKey": "id"})
    except MeiliError:
        pass  # already exists; settings still get applied below
    return await _request("PATCH", f"/indexes/{index}/settings", json=INDEX_SETTINGS[index])


async def health() -> bool:
    try:
        payload = await _request("GET", "/health")
    except MeiliError:
        return False
    return (payload or {}).get("status") == "available"
