"""Saved GIFs: a user's favourite GIPHY and KLIPY GIFs, organised into lists they name.

A GIF is saved once (per provider id) and can be in several lists, like bookmarks and their
folders. Everything here is private to its owner.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.database import get_db
from app.models.gifs import GifList, GifListItem, SavedGif
from app.models.user import User
from app.schemas.gifs import (
    GifListRequest, GifListResponse, GifListsResponse, SaveGifRequest, SavedGifResponse,
    SavedGifsResponse, SetGifListsRequest,
)

router = APIRouter(prefix="/gifs", tags=["gifs"])

MAX_SAVED = 500
MAX_LISTS = 50
PAGE = 60


async def _own_list(db: AsyncSession, list_id: int, user_id: int) -> GifList:
    lst = await db.get(GifList, list_id)
    if lst is None or lst.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "List not found.")
    return lst


async def _own_saved(db: AsyncSession, saved_id: int, user_id: int) -> SavedGif:
    gif = await db.get(SavedGif, saved_id)
    if gif is None or gif.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "GIF not found.")
    return gif


async def _set_lists(db: AsyncSession, gif: SavedGif, list_ids: list[int], user_id: int) -> None:
    wanted = list(dict.fromkeys(list_ids))
    for lid in wanted:
        await _own_list(db, lid, user_id)
    await db.execute(delete(GifListItem).where(GifListItem.saved_gif_id == gif.id))
    for lid in wanted:
        db.add(GifListItem(list_id=lid, saved_gif_id=gif.id))


async def _lists_of(db: AsyncSession, gif_ids: list[int]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = defaultdict(list)
    if gif_ids:
        for item in (await db.execute(
            select(GifListItem).where(GifListItem.saved_gif_id.in_(gif_ids))
        )).scalars():
            out[item.saved_gif_id].append(item.list_id)
    return out


# KLIPY's terms don't allow its GIFs in the same grid as another provider's, so the app asks for
# the ones of the provider it is using. Omitted = everything.
Provider = Literal["giphy", "klipy"]


def _from_provider(provider: str):
    is_klipy = SavedGif.giphy_id.startswith("klipy:")
    return is_klipy if provider == "klipy" else ~is_klipy


def _out(gif: SavedGif, list_ids: list[int]) -> SavedGifResponse:
    return SavedGifResponse(id=gif.id, giphy_id=gif.giphy_id, url=gif.url,
                            preview_url=gif.preview_url, width=gif.width, height=gif.height, list_ids=list_ids)


@router.get("/saved", response_model=SavedGifsResponse)
async def saved_gifs(
    list_id: int | None = Query(None, description="only this list; omit for everything saved"),
    cursor: int | None = Query(None, ge=1, description="last id of the previous page"),
    giphy_id: str | None = Query(None, max_length=255, description="just this GIF, if saved (0 or 1 items)"),
    provider: Provider | None = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Saved GIFs, newest first."""
    stmt = select(SavedGif).where(SavedGif.user_id == current_user.id)
    if list_id is not None:
        await _own_list(db, list_id, current_user.id)
        stmt = stmt.join(GifListItem, GifListItem.saved_gif_id == SavedGif.id).where(GifListItem.list_id == list_id)
    if giphy_id is not None:
        stmt = stmt.where(SavedGif.giphy_id == giphy_id)
    if provider is not None:
        stmt = stmt.where(_from_provider(provider))
    if cursor is not None:
        stmt = stmt.where(SavedGif.id < cursor)
    rows = (await db.execute(stmt.order_by(SavedGif.id.desc()).limit(PAGE + 1))).scalars().all()
    has_more = len(rows) > PAGE
    rows = rows[:PAGE]
    lists = await _lists_of(db, [g.id for g in rows])
    return SavedGifsResponse(
        items=[_out(g, lists.get(g.id, [])) for g in rows],
        next_cursor=rows[-1].id if has_more and rows else None,
    )


@router.post("/saved", response_model=SavedGifResponse)
async def save_gif(
    body: SaveGifRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Save a GIF (idempotent per provider id). With list_ids, it's put in exactly those lists."""
    gif = await db.scalar(
        select(SavedGif).where(SavedGif.user_id == current_user.id, SavedGif.giphy_id == body.giphy_id)
    )
    if gif is None:
        count = await db.scalar(select(func.count()).select_from(SavedGif).where(SavedGif.user_id == current_user.id))
        if (count or 0) >= MAX_SAVED:
            raise HTTPException(status.HTTP_409_CONFLICT, f"You can save up to {MAX_SAVED} GIFs. Remove some first.")
        gif = SavedGif(user_id=current_user.id, giphy_id=body.giphy_id, url=body.url,
                       preview_url=body.preview_url, width=body.width, height=body.height)
        db.add(gif)
        await db.flush()
    if body.list_ids is not None:
        await _set_lists(db, gif, body.list_ids, current_user.id)
    await db.commit()
    lists = await _lists_of(db, [gif.id])
    return _out(gif, lists.get(gif.id, []))


@router.put("/saved/{saved_id}/lists", response_model=SavedGifResponse)
async def set_gif_lists(
    saved_id: int, body: SetGifListsRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Put a saved GIF in exactly these lists ([] = in none, still saved)."""
    gif = await _own_saved(db, saved_id, current_user.id)
    await _set_lists(db, gif, body.list_ids, current_user.id)
    await db.commit()
    lists = await _lists_of(db, [gif.id])
    return _out(gif, lists.get(gif.id, []))


@router.delete("/saved/{saved_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unsave_gif(
    saved_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Remove from saved (and so from every list)."""
    gif = await _own_saved(db, saved_id, current_user.id)
    await db.delete(gif)
    await db.commit()


@router.get("/lists", response_model=GifListsResponse)
async def gif_lists(
    provider: Provider | None = Query(None),
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """The user's lists, oldest first (the order they made them), with counts and a preview.
    With [provider], only its GIFs are counted and previewed."""
    lists = (await db.execute(
        select(GifList).where(GifList.user_id == current_user.id).order_by(GifList.id)
    )).scalars().all()
    ids = [lst.id for lst in lists]
    counts: dict[int, int] = {}
    previews: dict[int, list[str]] = defaultdict(list)
    if ids:
        wanted = [GifListItem.list_id.in_(ids)]
        if provider is not None:
            wanted.append(_from_provider(provider))
        counts = dict((await db.execute(
            select(GifListItem.list_id, func.count())
            .join(SavedGif, SavedGif.id == GifListItem.saved_gif_id)
            .where(*wanted).group_by(GifListItem.list_id)
        )).all())
        for list_id, url in (await db.execute(
            select(GifListItem.list_id, func.coalesce(SavedGif.preview_url, SavedGif.url))
            .join(SavedGif, SavedGif.id == GifListItem.saved_gif_id)
            .where(*wanted)
            .order_by(GifListItem.added_at.desc())
        )).all():
            if len(previews[list_id]) < 4:
                previews[list_id].append(url)
    return GifListsResponse(items=[
        GifListResponse(id=lst.id, name=lst.name, count=counts.get(lst.id, 0), preview_urls=previews.get(lst.id, []))
        for lst in lists
    ])


@router.post("/lists", response_model=GifListResponse, status_code=status.HTTP_201_CREATED)
async def create_gif_list(
    body: GifListRequest, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    count = await db.scalar(select(func.count()).select_from(GifList).where(GifList.user_id == current_user.id))
    if (count or 0) >= MAX_LISTS:
        raise HTTPException(status.HTTP_409_CONFLICT, f"You can have up to {MAX_LISTS} lists.")
    lst = GifList(user_id=current_user.id, name=body.name)
    db.add(lst)
    await db.commit()
    await db.refresh(lst)
    return GifListResponse(id=lst.id, name=lst.name)


@router.patch("/lists/{list_id}", response_model=GifListResponse)
async def rename_gif_list(
    list_id: int, body: GifListRequest,
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    lst = await _own_list(db, list_id, current_user.id)
    lst.name = body.name
    await db.commit()
    return GifListResponse(id=lst.id, name=lst.name)


@router.delete("/lists/{list_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_gif_list(
    list_id: int, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Deletes the list; its GIFs stay saved."""
    lst = await _own_list(db, list_id, current_user.id)
    await db.delete(lst)
    await db.commit()
