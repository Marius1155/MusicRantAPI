"""Lambda for the housekeeping crons that moved off Celery Beat.

One function, fanned out by EventBridge Scheduler: each schedule passes a constant
input {"job": "<name>"}. These run one-at-a-time on a schedule, so there is no
connection-storm concern (one invocation = one DB connection through the proxy).
"""
from __future__ import annotations

import asyncio
import logging

from app.core.database import dispose_engines
from app.core.redis import dispose_redis
from app.workers.account_tasks import _purge_deleted_accounts
from app.workers.feed_tasks import _refresh_global_hot_posts
from app.workers.similarity_tasks import _refresh_artist_similarity
from app.workers.subscription_tasks import (
    _expire_comped_subscriptions,
    _notify_expiring_trials,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_JOBS = {
    "purge_deleted_accounts": _purge_deleted_accounts,
    "refresh_artist_similarity": _refresh_artist_similarity,
    "expire_comped_subscriptions": _expire_comped_subscriptions,
    "notify_expiring_trials": _notify_expiring_trials,
    "refresh_global_hot_posts": _refresh_global_hot_posts,
}


def handler(event, context):
    job = (event or {}).get("job")
    fn = _JOBS.get(job)
    if fn is None:
        raise ValueError(f"unknown cron job {job!r}; expected one of {sorted(_JOBS)}")
    logger.info("running cron job %s", job)
    asyncio.run(_run(fn))
    return {"ok": True, "job": job}


async def _run(fn):
    """Same loop-bound-pool discipline as the Celery worker's run_async.

    A warm Lambda container reuses this module across invocations, each on a fresh
    asyncio.run() loop, so the pooled asyncpg and redis connections must not outlive the
    loop that opened them.
    """
    try:
        await fn()
    finally:
        try:
            await dispose_engines()
        finally:
            await dispose_redis()
