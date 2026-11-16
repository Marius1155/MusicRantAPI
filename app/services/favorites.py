"""Profile favourites: a user's ranked picks per content type, shown at the top of their profile.

Each category is replaced as a whole (the list order is the ranking), so adding, removing and
reordering are the same write. Cards are resolved through the ordering resolver, the same
title/image/artists shape posts use.
"""
from __future__ import annotations

from collections import defaultdict

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.media import Cover, CoverStatus
from app.models.user import ProfileFavorite
from app.schemas.profile import FavoriteCategory, FavoriteItem
from app.services.catalog.orderings import resolve_orderings

# Also the order the categories appear in on a profile.
FAVORITE_TYPES = (
    "artists", "projects", "songs", "music_videos", "performance_videos", "covers", "events",
)


def clean_ids(content_type: str, object_ids: list[int]) -> list[int]:
    """Validate a category write: known type, no repeats, within the cap. Order is kept."""
    if content_type not in FAVORITE_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown favourites category.")
    ids = list(dict.fromkeys(object_ids))
    if len(ids) > settings.FAVORITES_PER_TYPE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"You can have at most {settings.FAVORITES_PER_TYPE} favourites per category.",
        )
    return ids


def _categories(rows, resolved) -> list[FavoriteCategory]:
    by_type: dict[str, list[FavoriteItem]] = defaultdict(list)
    for row in rows:
        obj = resolved.get((row.content_type, row.object_id))
        if obj is None:
            continue  # the object was removed from the catalog
        items = by_type[row.content_type]
        items.append(FavoriteItem(object_id=row.object_id, rank=len(items) + 1, object=obj))
    return [
        FavoriteCategory(content_type=ct, items=by_type[ct])
        for ct in FAVORITE_TYPES if by_type.get(ct)
    ]


async def favorites_for(db: AsyncSession, user_id: int) -> list[FavoriteCategory]:
    """Every non-empty category, each in rank order."""
    rows = (await db.execute(
        select(ProfileFavorite)
        .where(ProfileFavorite.user_id == user_id)
        .order_by(ProfileFavorite.content_type, ProfileFavorite.position)
    )).scalars().all()
    if not rows:
        return []
    return _categories(rows, await resolve_orderings(db, rows))


async def set_favorites(
    db: AsyncSession, user_id: int, content_type: str, object_ids: list[int]
) -> FavoriteCategory:
    """Replace one category with `object_ids`, first = number one."""
    ids = clean_ids(content_type, object_ids)
    rows = [
        ProfileFavorite(user_id=user_id, content_type=content_type, object_id=oid, position=i)
        for i, oid in enumerate(ids)
    ]
    resolved = await resolve_orderings(db, rows)
    known = {oid for (_, oid) in resolved}
    if content_type == "covers" and ids:
        # pending/disapproved uploads are not public
        known &= set((await db.execute(
            select(Cover.id).where(Cover.id.in_(ids), Cover.status == CoverStatus.APPROVED)
        )).scalars().all())
    if any(oid not in known for oid in ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "One of those isn't in the catalog.")
    await db.execute(delete(ProfileFavorite).where(
        ProfileFavorite.user_id == user_id, ProfileFavorite.content_type == content_type,
    ))
    db.add_all(rows)
    await db.commit()
    cats = _categories(rows, resolved)
    return cats[0] if cats else FavoriteCategory(content_type=content_type, items=[])
