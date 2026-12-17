"""Sharing posts/reviews, profiles, and catalog objects into conversations.

A SHARE message stores only a (content_type, object_id) reference; this module validates
what's shareable and hydrates a compact preview card for it (batched per type, reusing the
catalog card builders), so the recipient renders the share inline without a second fetch.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artist import Artist
from app.models.event import Event, EventSeries
from app.models.media import Cover, CoverStatus, MusicVideo, PerformanceVideo
from app.models.music import Project, Song
from app.models.social import Review
from app.models.user import User
from app.schemas.common import CoverRef
from app.services.catalog.builders import (
    artist_summaries,
    event_series_summaries,
    event_summaries,
    music_video_summaries,
    performance_summaries,
    project_summaries,
    song_summaries,
)

# content_type -> (model, the SharedEntity field that carries its summary)
_CATALOG = {
    "projects": (Project, "project"),
    "songs": (Song, "song"),
    "artists": (Artist, "artist"),
    "music_videos": (MusicVideo, "music_video"),
    "performance_videos": (PerformanceVideo, "performance"),
    "events": (Event, "event"),
    "event_series": (EventSeries, "event_series"),
    "covers": (Cover, "cover"),
}
SHAREABLE_TYPES = set(_CATALOG) | {"reviews", "users"}


def _review_kind(r: Review) -> str:
    if r.repost_of_id is not None:
        return "repost"
    if r.content_type is not None:
        return "review"
    if r.parent_id is not None:
        return "reply"
    return "post"


async def entity_exists(db: AsyncSession, content_type: str, object_id: int) -> bool:
    """Whether a shareable entity exists and is shareable right now."""
    if content_type not in SHAREABLE_TYPES:
        return False
    if content_type == "reviews":
        r = await db.get(Review, object_id)
        return r is not None and not r.is_deleted
    if content_type == "users":
        u = await db.get(User, object_id)
        return u is not None and u.is_active and u.deleted_at is None
    entity = await db.get(_CATALOG[content_type][0], object_id)
    if isinstance(entity, Cover) and entity.status != CoverStatus.APPROVED:
        return False  # not public until an admin approves it
    return entity is not None


def _user_mini(u: User) -> dict:
    return {"id": u.id, "username": u.username, "display_name": u.display_name,
            "profile_picture": u.profile_picture, "subscription_tier": u.subscription_tier.value}


async def _catalog_summaries(db: AsyncSession, content_type: str, rows: list):
    if content_type == "songs":
        return await song_summaries(db, rows)
    if content_type == "projects":
        return await project_summaries(db, rows)
    if content_type == "artists":
        return artist_summaries(rows)
    if content_type == "music_videos":
        return music_video_summaries(rows)
    if content_type == "performance_videos":
        return performance_summaries(rows)
    if content_type == "events":
        return event_summaries(rows)
    if content_type == "event_series":
        return event_series_summaries(rows)
    if content_type == "covers":
        return [CoverRef.model_validate(r) for r in rows]
    return []


async def hydrate_shared(db: AsyncSession, refs) -> dict[tuple[str, int], dict]:
    """refs = iterable of (content_type, object_id). Returns {(ct, oid): preview_dict} for
    those that resolve (missing/deleted ones are simply absent -> caller marks unavailable)."""
    by_type: dict[str, list[int]] = defaultdict(list)
    for ct, oid in set(refs):
        if ct in SHAREABLE_TYPES:
            by_type[ct].append(oid)
    out: dict[tuple[str, int], dict] = {}

    for ct, ids in by_type.items():
        if ct == "users":
            for u in (await db.execute(
                select(User).where(User.id.in_(ids), User.is_active.is_(True), User.deleted_at.is_(None))
            )).scalars():
                out[(ct, u.id)] = {"content_type": ct, "object_id": u.id, "available": True,
                                   "user": _user_mini(u)}
        elif ct == "reviews":
            reviews = [r for r in (await db.execute(
                select(Review).where(Review.id.in_(ids), Review.is_deleted.is_(False))
            )).scalars()]
            authors = {u.id: u for u in (await db.execute(
                select(User).where(User.id.in_({r.user_id for r in reviews}))
            )).scalars()}
            for r in reviews:
                author = authors.get(r.user_id)
                out[(ct, r.id)] = {
                    "content_type": ct, "object_id": r.id, "available": True,
                    "review": {
                        "id": r.id, "kind": _review_kind(r),
                        "stars": float(r.stars) if r.stars is not None else None,
                        "text": (r.text or "")[:280],
                        "content_type": r.content_type, "object_id": r.object_id,
                        "author": _user_mini(author) if author else None,
                    },
                }
        else:
            model, field = _CATALOG[ct]
            rows = {r.id: r for r in (await db.execute(select(model).where(model.id.in_(ids)))).scalars()}
            ordered = [rows[i] for i in ids if i in rows]
            for row, summ in zip(ordered, await _catalog_summaries(db, ct, ordered)):
                out[(ct, row.id)] = {"content_type": ct, "object_id": row.id, "available": True,
                                     field: summ.model_dump()}
    return out
