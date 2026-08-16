"""Private bookmarks with multi-folder categories. A post is saved once (drives the
public bookmarks_count) and can sit in several named folders."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.api.reviews import build_review_response
from app.core.config import settings
from app.core.database import get_db
from app.models.social import Bookmark, BookmarkCategory, BookmarkInCategory, Review
from app.models.user import User
from app.schemas.bookmark import (
    BookmarkFeedResponse, BookmarkRequest, BookmarkStateResponse, CategoryCreateRequest,
    CategoryListResponse, CategoryRenameRequest, CategoryResponse,
)
from app.services.counters import bump_review_counter

router = APIRouter(tags=["bookmarks"])


async def _own_category(db: AsyncSession, category_id: int, user_id: int) -> BookmarkCategory:
    cat = await db.get(BookmarkCategory, category_id)
    if cat is None or cat.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Category not found.")
    return cat


# Bookmarking

@router.post("/reviews/{review_id}/bookmark", response_model=BookmarkStateResponse)
async def bookmark(
    review_id: int,
    body: BookmarkRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    review = await db.get(Review, review_id)
    if review is None or review.is_deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")

    bm = await db.scalar(
        select(Bookmark).where(Bookmark.user_id == current_user.id, Bookmark.review_id == review_id)
    )
    if bm is None:
        bm = Bookmark(user_id=current_user.id, review_id=review_id)
        db.add(bm)
        try:
            await db.flush()
        except IntegrityError:  # raced another save
            await db.rollback()
            bm = await db.scalar(
                select(Bookmark).where(Bookmark.user_id == current_user.id, Bookmark.review_id == review_id)
            )
        else:
            await bump_review_counter(db, review_id, Review.bookmarks_count, 1)

    if body.category_ids is not None:
        await _set_membership(db, bm, set(body.category_ids), current_user.id)

    await db.commit()
    current = (await db.execute(
        select(BookmarkInCategory.category_id).where(BookmarkInCategory.bookmark_id == bm.id)
    )).scalars().all()
    return BookmarkStateResponse(review_id=review_id, category_ids=list(current))


async def _set_membership(db: AsyncSession, bm: Bookmark, target: set[int], user_id: int) -> None:
    # validate every target category belongs to the user
    if target:
        owned = set((await db.execute(
            select(BookmarkCategory.id).where(
                BookmarkCategory.id.in_(target), BookmarkCategory.user_id == user_id
            )
        )).scalars().all())
        missing = target - owned
        if missing:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown category ids: {sorted(missing)}")

    current = set((await db.execute(
        select(BookmarkInCategory.category_id).where(BookmarkInCategory.bookmark_id == bm.id)
    )).scalars().all())
    for cat_id in target - current:
        count = await db.scalar(
            select(func.count()).select_from(BookmarkInCategory).where(BookmarkInCategory.category_id == cat_id)
        )
        if (count or 0) >= settings.BOOKMARK_FOLDER_ITEM_CAP:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"That folder is full (max {settings.BOOKMARK_FOLDER_ITEM_CAP}).")
        db.add(BookmarkInCategory(bookmark_id=bm.id, category_id=cat_id))
    to_remove = current - target
    if to_remove:
        await db.execute(
            delete(BookmarkInCategory).where(
                BookmarkInCategory.bookmark_id == bm.id, BookmarkInCategory.category_id.in_(to_remove)
            )
        )


@router.delete("/reviews/{review_id}/bookmark", status_code=status.HTTP_204_NO_CONTENT)
async def unbookmark(
    review_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    bm = await db.scalar(
        select(Bookmark).where(Bookmark.user_id == current_user.id, Bookmark.review_id == review_id)
    )
    if bm is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not bookmarked.")
    await db.delete(bm)  # cascades folder memberships
    await bump_review_counter(db, review_id, Review.bookmarks_count, -1)
    await db.commit()


# Categories

@router.post("/bookmark-categories", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
async def create_category(
    body: CategoryCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    count = await db.scalar(
        select(func.count()).select_from(BookmarkCategory).where(BookmarkCategory.user_id == current_user.id)
    )
    if (count or 0) >= settings.BOOKMARK_CATEGORY_CAP:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"You can have at most {settings.BOOKMARK_CATEGORY_CAP} folders.")
    cat = BookmarkCategory(user_id=current_user.id, name=body.name)
    db.add(cat)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have a folder with that name.")
    await db.refresh(cat)
    return CategoryResponse(id=cat.id, name=cat.name, item_count=0)


@router.patch("/bookmark-categories/{category_id}", response_model=CategoryResponse)
async def rename_category(
    category_id: int,
    body: CategoryRenameRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cat = await _own_category(db, category_id, current_user.id)
    cat.name = body.name
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have a folder with that name.")
    count = await db.scalar(
        select(func.count()).select_from(BookmarkInCategory).where(BookmarkInCategory.category_id == category_id)
    )
    return CategoryResponse(id=cat.id, name=cat.name, item_count=count or 0)


@router.delete("/bookmark-categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    category_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Deletes the folder; the bookmarks themselves stay (just lose this folder)."""
    cat = await _own_category(db, category_id, current_user.id)
    await db.delete(cat)  # cascades memberships only
    await db.commit()


@router.get("/bookmark-categories", response_model=CategoryListResponse)
async def list_categories(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        select(BookmarkCategory.id, BookmarkCategory.name, func.count(BookmarkInCategory.id))
        .outerjoin(BookmarkInCategory, BookmarkInCategory.category_id == BookmarkCategory.id)
        .where(BookmarkCategory.user_id == current_user.id)
        .group_by(BookmarkCategory.id, BookmarkCategory.name)
        .order_by(BookmarkCategory.created_at.desc())
    )).all()
    return CategoryListResponse(
        items=[CategoryResponse(id=i, name=n, item_count=c) for i, n, c in rows]
    )


@router.get("/bookmarks", response_model=BookmarkFeedResponse)
async def list_bookmarks(
    category_id: int | None = Query(None),
    uncategorized: bool = Query(False),
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    base = select(Review).join(Bookmark, Bookmark.review_id == Review.id).where(
        Bookmark.user_id == current_user.id, Review.is_deleted.is_(False)
    )
    if category_id is not None:
        await _own_category(db, category_id, current_user.id)
        base = base.join(BookmarkInCategory, BookmarkInCategory.bookmark_id == Bookmark.id).where(
            BookmarkInCategory.category_id == category_id
        )
    elif uncategorized:
        base = base.where(~select(BookmarkInCategory.id).where(
            BookmarkInCategory.bookmark_id == Bookmark.id
        ).exists())

    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(Bookmark.created_at.desc()).limit(limit).offset(offset)
    )).scalars().all()
    items = [await build_review_response(db, r, current_user) for r in rows]
    return BookmarkFeedResponse(items=items, total=total or 0, limit=limit, offset=offset)
