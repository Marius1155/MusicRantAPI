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
    },
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,           # fire-and-forget; no result storage needed
    worker_prefetch_multiplier=1,  # important: don't prefetch for long-running import tasks
    task_acks_late=True,           # re-queue task if worker crashes mid-execution
    beat_schedule={
        "mb-replication-hourly": {
            "task": "app.workers.import_tasks.process_mb_replication",
            "schedule": crontab(minute=5),   # fires at :05 past each hour
            "options": {"queue": "import"},
        },
    },
)


def run_async(coro) -> None:
    """Run an async coroutine from a sync Celery task."""
    asyncio.run(coro)
