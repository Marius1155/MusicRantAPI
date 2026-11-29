from __future__ import annotations

import asyncio
import logging
import os
import time

from celery import Celery
from celery.signals import task_failure, task_success, worker_process_shutdown
from celery.schedules import crontab

from app.core.config import settings

logger = logging.getLogger(__name__)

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
        "app.workers.search_tasks",
        # Was only ever registered because another module happened to import it.
        "app.workers.video_tasks",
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
        "app.workers.video_tasks.*":        {"queue": "normal"},
        # Single-item search indexing only; bulk catalog work rides the import path inline.
        "app.workers.search_tasks.*":       {"queue": "normal"},
    },
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,           # fire-and-forget; no result storage needed
    worker_prefetch_multiplier=1,  # important: don't prefetch for long-running import tasks
    task_acks_late=True,           # re-queue task if worker crashes mid-execution
    # Housekeeping crons (BEAT_JOBS below). Beat runs them unless CRONS_VIA_EVENTBRIDGE, in
    # which case EventBridge Scheduler invokes infra/lambda/cron_handler.py, which enqueues the
    # very same jobs; infra/sam/template.yaml's schedules are generated from BEAT_JOBS.
    # Dump-based MB derivation is always run manually from the EC2 (sync_from_dump.py).
    beat_schedule=(
        {
            "delete-pending-accounts": {
                "task": "app.workers.account_tasks.delete_pending_accounts",
                "schedule": crontab(minute="*/15"),
            },
            "purge-deleted-accounts": {
                "task": "app.workers.account_tasks.purge_deleted_accounts",
                "schedule": crontab(hour=3, minute=30),
            },
            "prune-unverified-accounts": {
                "task": "app.workers.account_tasks.prune_unverified_accounts",
                "schedule": crontab(hour=3, minute=15),
            },
            "prune-refresh-tokens": {
                "task": "app.workers.account_tasks.prune_refresh_tokens",
                "schedule": crontab(hour=3, minute=20),
            },
            "replay-failed-project-writes": {
                "task": "app.workers.import_tasks.replay_failed_project_writes",
                "schedule": crontab(hour=5, minute=0),
            },
            "expire-comped-subscriptions": {
                "task": "app.workers.subscription_tasks.expire_comped_subscriptions",
                "schedule": crontab(hour=3, minute=45),
            },
            "expire-lapsed-paid-subscriptions": {
                "task": "app.workers.subscription_tasks.expire_lapsed_paid_subscriptions",
                "schedule": crontab(hour=3, minute=50),
            },
            "lift-expired-suspensions": {
                "task": "app.workers.subscription_tasks.lift_expired_suspensions",
                "schedule": crontab(minute="*/30"),
            },
            "notify-expiring-trials": {
                "task": "app.workers.subscription_tasks.notify_expiring_trials",
                "schedule": crontab(hour=16, minute=0),
            },
            "refresh-global-hot-posts": {
                "task": "app.workers.feed_tasks.refresh_global_hot_posts",
                "schedule": crontab(minute="*/15"),
            },
            # Applies one bounded slice of an open dump-sync run. Cheap and a no-op when no
            # run is open, so it can tick often; the ledger makes each tick resumable.
            "drain-sync-ledger": {
                "task": "app.workers.import_tasks.drain_sync_ledger",
                "schedule": crontab(minute="*/5"),
                # expires: a tick that has not started within its own interval is dropped
                # rather than run late. Without it, ticks queued behind a slow drain pile up
                # and all fire at once the moment the worker frees.
                "options": {"queue": "import", "expires": 280},
            },
            "refresh-artist-similarity": {
                "task": "app.workers.similarity_tasks.refresh_artist_similarity",
                "schedule": crontab(hour=4, minute=0),
            },
        }
    ),
)

# The schedule is the source of truth for both schedulers (Beat and EventBridge).
BEAT_JOBS = dict(celery_app.conf.beat_schedule)
if settings.CRONS_VIA_EVENTBRIDGE:
    celery_app.conf.beat_schedule = {}

# Cron heartbeat (M22): every scheduled job logs one line when it finishes, whoever started
# it (Beat or the cron Lambda). A metric filter per job counts CRON_OK; an alarm that treats
# missing data as breaching fires when a job stops finishing - a silently dead Beat included.
_JOB_BY_TASK = {entry["task"]: name for name, entry in BEAT_JOBS.items()}


@task_success.connect
def _cron_ok(sender=None, **_kwargs) -> None:
    job = _JOB_BY_TASK.get(getattr(sender, "name", ""))
    if job:
        logger.info("CRON_OK job=%s", job)


@task_failure.connect
def _cron_failed(sender=None, exception=None, **_kwargs) -> None:
    job = _JOB_BY_TASK.get(getattr(sender, "name", ""))
    if job:
        logger.error("CRON_FAILED job=%s error=%s", job, type(exception).__name__ if exception else "?")


def run_async(coro) -> None:
    """Run an async coroutine from a sync Celery task, on the persistent per-process loop
    when CELERY_PERSISTENT_LOOP is on, otherwise on a fresh one (see _run_on_fresh_loop)."""
    if settings.CELERY_PERSISTENT_LOOP:
        _run_on_persistent_loop(coro)
    else:
        _run_on_fresh_loop(coro)


def _run_on_fresh_loop(coro) -> None:
    """Each call uses a fresh event loop, so we dispose the pooled clients afterward: both
    asyncpg and redis.asyncio bind a pooled connection to the loop that opened it, and
    reusing one under the next task's loop raises "another operation is in progress" /
    "got Future attached to a different loop". Redis matters as much as the DB here - it was
    missed originally, which killed every Redis-touching task after the first in a worker.
    """
    from app.core.database import dispose_engines
    from app.core.redis import dispose_redis

    from app.core import tasks as bg_tasks

    async def _run():
        try:
            await coro
            await bg_tasks.drain()  # follow-up enqueues must land before the loop closes
        finally:
            # Both always run: leaving Redis pooled on a dead loop is what caused the outage.
            try:
                await dispose_engines()
            finally:
                await dispose_redis()

    asyncio.run(_run())


# Persistent loop (D12). Celery's prefork pool runs each worker process's tasks one at a time,
# so one loop per process is enough. Pools opened on it stay open between tasks instead of a
# TLS handshake to Postgres and Valkey per task. The loop is created lazily, in the child
# (after the fork), and is thrown away - with its pools - whenever a task fails, so a task
# that broke a connection or the loop can never poison the next one.

_loop: asyncio.AbstractEventLoop | None = None
_loop_pid: int | None = None
_loop_idle_since: float = 0.0
# Longer than this between tasks and Redis reconnects first: an idle connection Valkey (or
# something in between) dropped would otherwise fail the next task. Postgres pings anyway.
_REDIS_IDLE_RESET_SEC = 60.0


def _persistent_loop() -> asyncio.AbstractEventLoop:
    global _loop, _loop_pid
    if _loop is None or _loop.is_closed() or _loop_pid != os.getpid():
        _loop = asyncio.new_event_loop()
        _loop_pid = os.getpid()
    return _loop


def _run_on_persistent_loop(coro) -> None:
    global _loop, _loop_idle_since
    from app.core import tasks as bg_tasks
    from app.core.redis import dispose_redis

    loop = _persistent_loop()
    asyncio.set_event_loop(loop)
    if _loop_idle_since and time.monotonic() - _loop_idle_since > _REDIS_IDLE_RESET_SEC:
        loop.run_until_complete(dispose_redis())

    async def _run():
        await coro
        await bg_tasks.drain()  # follow-up enqueues must land, as on a fresh loop

    try:
        loop.run_until_complete(_run())
    except BaseException:
        # Back to the fresh-loop behaviour for the next task: pools closed, loop dropped.
        _discard_loop(loop)
        raise
    else:
        _cancel_leftovers(loop)  # asyncio.run would cancel stragglers too
    finally:
        _loop_idle_since = time.monotonic()


def _cancel_leftovers(loop: asyncio.AbstractEventLoop) -> None:
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))


def _discard_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    from app.core.database import dispose_engines
    from app.core.redis import dispose_redis

    try:
        _cancel_leftovers(loop)
        for dispose in (dispose_engines, dispose_redis):
            try:
                loop.run_until_complete(dispose())
            except Exception:
                logger.warning("pool dispose failed while discarding the worker loop", exc_info=True)
    finally:
        loop.close()
        if _loop is loop:
            _loop = None


@worker_process_shutdown.connect
def _close_persistent_loop(**_kwargs) -> None:
    if _loop is not None and not _loop.is_closed():
        _discard_loop(_loop)
