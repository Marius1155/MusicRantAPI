"""Paging for the catalog lists.

Every list used to run an exact COUNT next to its page query. On anything large that costs more
than the page itself (7s to count one artist's 50k songs, 8s to count the songs in pop) and the
client never shows the number - it only needs to know whether there's another page. So we fetch
one row past the page instead: `total` is exact until it isn't, which is enough to page and to
decide whether a rail gets a "see all" arrow.
"""
from __future__ import annotations

import inspect
from typing import Any, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.common import Paginated


async def paged(
    db: AsyncSession,
    base,
    *,
    limit: int,
    offset: int,
    order_by: tuple,
    build: Callable[[list[Any]], Any],
) -> Paginated:
    """Run `base` as one page and shape the response. `build` turns rows into summaries and may
    be sync or async."""
    rows = list((await db.execute(
        base.order_by(*order_by).limit(limit + 1).offset(offset)
    )).scalars().all())
    has_more = len(rows) > limit
    items = build(rows[:limit])
    if inspect.isawaitable(items):
        items = await items
    return Paginated(
        items=items,
        total=offset + len(items) + (1 if has_more else 0),
        limit=limit,
        offset=offset,
    )
