from __future__ import annotations

import asyncio

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings

celery_app = Celery(
    "musicrant",
    include=[
        "app.workers.import_tasks",
        "app.workers.apple_tasks",
        "app.workers.cover_tasks",
        "app.workers.artist_photo_tasks",
        "app.workers.account_tasks",
        "app.workers.notification_tasks",
        "app.workers.similarity_tasks",
        "app.workers.subscription_tasks",
        "app.workers.rating_tasks",
        "app.workers.feed_tasks",
    ],
)

celery_app.conf.update(
    broker_url="sqs://",
    broker_transport_options={
        "region": settings.AWS_REGION,
        "predefined_queues": {
            "high_priority": {"url": settings.SQS_HIGH_PRIORITY_URL},
            "normal":        {"url": settings.SQS_NORMAL_URL},
            "import":        {"url": settings.SQS_IMPORT_URL},
            "enrichment":    {"url": settings.SQS_ENRICHMENT_URL},
        },
    },
    task_default_queue="normal",
    task_routes={
        "app.workers.import_tasks.*": {"queue": "import"},
        # Lazy on-access enrichment shares one queue: Apple lookups + cover uploads.
        "app.workers.apple_tasks.*":  {"queue": "enrichment"},
        "app.workers.cover_tasks.*":  {"queue": "enrichment"},
        "app.workers.artist_photo_tasks.*": {"queue": "enrichment"},
        # Push notifications go on the high-priority queue (chat/notifications).
        "app.workers.notification_tasks.*": {"queue": "high_priority"},
        "app.workers.account_tasks.*":      {"queue": "normal"},
        "app.workers.similarity_tasks.*":   {"queue": "normal"},
        "app.workers.subscription_tasks.*": {"queue": "normal"},
        "app.workers.rating_tasks.*":       {"queue": "normal"},
        "app.workers.feed_tasks.*":         {"queue": "normal"},
    },
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,           # fire-and-forget; no result storage needed
    worker_prefetch_multiplier=1,  # important: don't prefetch for long-running import tasks
    task_acks_late=True,           # re-queue task if worker crashes mid-execution
    # Housekeeping crons. With JOBS_VIA_CELERY (thesis, lean/no-NAT) they run on Beat; in
    # production set JOBS_VIA_CELERY=false and they move to EventBridge -> cron Lambda.
    # Dump-based MB derivation is always run manually from the EC2 (sync_from_dump.py).
    beat_schedule=(
        {
            "purge-deleted-accounts": {
                "task": "app.workers.account_tasks.purge_deleted_accounts",
                "schedule": crontab(hour=3, minute=30),
            },
            "prune-unverified-accounts": {
                "task": "app.workers.account_tasks.prune_unverified_accounts",
                "schedule": crontab(hour=3, minute=15),
            },
            "replay-failed-project-writes": {
                "task": "app.workers.import_tasks.replay_failed_project_writes",
                "schedule": crontab(hour=5, minute=0),
            },
            "expire-comped-subscriptions": {
                "task": "app.workers.subscription_tasks.expire_comped_subscriptions",
                "schedule": crontab(hour=3, minute=45),
            },
            "notify-expiring-trials": {
                "task": "app.workers.subscription_tasks.notify_expiring_trials",
                "schedule": crontab(hour=16, minute=0),
            },
            "refresh-global-hot-posts": {
                "task": "app.workers.feed_tasks.refresh_global_hot_posts",
                "schedule": crontab(minute="*/15"),
            },
            "refresh-artist-similarity": {
                "task": "app.workers.similarity_tasks.refresh_artist_similarity",
                "schedule": crontab(hour=4, minute=0),
            },
        }
        if settings.JOBS_VIA_CELERY
        else {}
    ),
)


def run_async(coro) -> None:
    """Run an async coroutine from a sync Celery task.

    Each call uses a fresh event loop, so we dispose the DB engines afterward: pooled
    asyncpg connections are bound to the loop that opened them, and reusing one under the
    next task's loop raises "another operation is in progress".
    """
    from app.core.database import dispose_engines

    async def _run():
        try:
            await coro
        finally:
            await dispose_engines()

    asyncio.run(_run())
