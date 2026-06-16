from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.core.config import settings
from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.imports.musicbrainz.derive import derive_artists, derive_release_groups
from app.imports.musicbrainz.importers import ensure_import_state
from app.workers.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


# Full import kickoff (dispatched once to derive the whole mirror)

@celery_app.task(name="app.workers.import_tasks.kickoff_full_import")
def kickoff_full_import() -> None:
    run_async(_kickoff_full_import_async())


async def _kickoff_full_import_async() -> None:
    """Page through every allowed release group in the mirror, fanning out batches."""
    batch_size = settings.IMPORT_BATCH_SIZE
    total = 0
    mirror_factory = mirror_session_factory()
    async with mirror_factory() as mdb:
        async for batch in mq.iter_release_group_mbids(mdb, batch_size):
            derive_release_group_batch.apply_async(args=[batch], queue="import")
            total += len(batch)

    async with async_session_factory() as session:
        async with session.begin():
            state = await ensure_import_state(session)
            state.last_full_import_at = datetime.now(timezone.utc)

    logger.info("kickoff_full_import: enqueued derivation for %d release groups", total)


# Batch derivation tasks (Stage B)

@celery_app.task(
    name="app.workers.import_tasks.derive_release_group_batch",
    max_retries=3,
    default_retry_delay=60,
)
def derive_release_group_batch(rg_mbids: list[str]) -> None:
    try:
        run_async(_derive_release_group_batch_async(rg_mbids))
    except Exception as exc:
        raise derive_release_group_batch.retry(exc=exc)


async def _derive_release_group_batch_async(rg_mbids: list[str]) -> None:
    # bulk-derive music + search_text; covers stay lazy
    result = await derive_release_groups(rg_mbids)
    logger.debug(
        "Derived batch: %d artists, %d projects, %d songs",
        len(result.artist_ids), len(result.project_ids), len(result.song_ids),
    )


@celery_app.task(
    name="app.workers.import_tasks.derive_artists_batch",
    max_retries=3,
    default_retry_delay=60,
)
def derive_artists_batch(artist_mbids: list[str]) -> None:
    try:
        run_async(_derive_artists_batch_async(artist_mbids))
    except Exception as exc:
        raise derive_artists_batch.retry(exc=exc)


async def _derive_artists_batch_async(artist_mbids: list[str]) -> None:
    await derive_artists(artist_mbids)


# Incremental sync. Pre-launch this runs as an on-demand script after a dump reload
# (scripts/sync_from_dump.py); this task is the future automated/ECS hook for the same flow.

@celery_app.task(name="app.workers.import_tasks.process_mb_replication")
def process_mb_replication() -> None:
    """Automated incremental-sync hook. No-op for now; biweekly sync runs via sync_from_dump.py."""
    logger.info("process_mb_replication: no-op; run scripts/sync_from_dump.py after a dump reload")


def enqueue_incremental_derivation(
    rg_mbids: list[str] | None = None,
    artist_mbids: list[str] | None = None,
) -> None:
    """Fan out re-derivation for a set of changed release groups / artists."""
    size = settings.IMPORT_BATCH_SIZE
    for ids, task in ((rg_mbids, derive_release_group_batch), (artist_mbids, derive_artists_batch)):
        if not ids:
            continue
        for i in range(0, len(ids), size):
            task.apply_async(args=[ids[i:i + size]], queue="import")
