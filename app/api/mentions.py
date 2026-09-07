"""Mention picker: who to suggest when the user types '@' in a composer.

No query -> the 20 accounts they interact with most (UserAffinity). A query -> user
search (FTS). Blocked accounts are filtered out; mention_policy is enforced at post
time, not here (the picker stays cheap, the composer can still show the name)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.models.feed import UserAffinity
from app.models.user import User
from app.services.affinity import decayed_score_sql
from app.schemas.review import MentionSuggestion, MentionSuggestionsResponse
from app.search.fts import search_users
from app.search.meili import MeiliError
from app.services.relationships import is_blocked_either

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mentions"])


@router.get(
    "/mentions/suggestions",
    response_model=MentionSuggestionsResponse,
    dependencies=[Depends(rate_limit(60, 60, "mentionsuggest"))],
)
async def mention_suggestions(
    q: str = Query(default="", max_length=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    limit = settings.MENTION_SUGGEST_LIMIT
    if q.strip():
        # Degrade to no suggestions rather than failing the request. This is an autocomplete
        # inside the composer: a 5xx here would break posting itself, while an empty list
        # just means the picker offers nothing and the user carries on typing. /search/users
        # does 503 instead, because there the results *are* the response.
        try:
            users = await search_users(db, q.strip(), limit=limit)
        except MeiliError as exc:
            logger.warning("mention suggestions unavailable: %s", exc)
            users = []
    else:
        ids = (await db.execute(
            select(UserAffinity.user_b)
            .where(UserAffinity.user_a == current_user.id)
            .order_by(decayed_score_sql().desc())
            .limit(limit)
        )).scalars().all()
        users = []
        if ids:
            rows = (await db.execute(
                select(User).where(
                    User.id.in_(ids), User.is_active.is_(True), User.deleted_at.is_(None)
                )
            )).scalars().all()
            order = {uid: i for i, uid in enumerate(ids)}
            users = sorted(rows, key=lambda u: order.get(u.id, len(ids)))

    out = []
    for u in users:
        if u.id == current_user.id:
            continue
        if await is_blocked_either(db, current_user.id, u.id):
            continue
        out.append(MentionSuggestion.model_validate(u))
    return MentionSuggestionsResponse(items=out)
