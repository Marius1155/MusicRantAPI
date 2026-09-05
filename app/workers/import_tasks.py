from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.core.config import settings
from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.imports.musicbrainz.derive import derive_artists, derive_release_groups
from app.imports.musicbrainz.importers import ensure_import_state
from app.models.tasks import ImportTaskStatus, ImportTaskType, UnresolvedImportTask
from app.search import indexing, meili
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
    await _index_derived(result)


async def _index_derived(result) -> None:
    """Push what this batch just wrote into the search index.

    Inline rather than fanned out: a biweekly dump touches tens of thousands of release
    groups, and one Celery message per row would be absurd. Derivation already hands back
    exactly the ids it wrote, and a batch of IMPORT_BATCH_SIZE release groups is roughly a
    thousand songs - one push, riding this queue's existing parallelism.

    Best-effort: the catalog write is the real work and is already committed. The index is
    derived from Postgres and rebuildable, so a Meilisearch outage must not fail derivation
    or send the batch round the retry loop again.
    """
    if not meili.enabled():
        return
    async with async_session_factory() as db:
        for content_type, ids in (
            ("artists", result.artist_ids),
            ("projects", result.project_ids),
            ("songs", result.song_ids),
        ):
            await indexing.best_effort(indexing.sync_catalog(db, content_type, ids))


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
    artist_ids = await derive_artists(artist_mbids)
    if artist_ids and meili.enabled():
        async with async_session_factory() as db:
            await indexing.best_effort(indexing.sync_catalog(db, "artists", artist_ids))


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


# Self-healing replay of failed project writes

# Bounded so one bad night can't turn into an unbounded re-derivation; the rest are picked up
# on the next run. Anything still failing stays PENDING_ADMIN and simply comes round again.
REPLAY_LIMIT = 500
REPLAY_BATCH = 25


@celery_app.task(name="app.workers.import_tasks.replay_failed_project_writes")
def replay_failed_project_writes() -> None:
    run_async(_replay_failed_project_writes())


async def _replay_failed_project_writes() -> None:
    """Re-derive release groups whose project write failed, so orphan songs heal themselves.

    Songs commit before projects (the 3-tx split is deliberate - see CLAUDE.md), so a failed
    projects tx leaves songs with no album. derive.py records those release groups; this
    replays them. Derivation is idempotent, so a replay that was already fixed is a no-op.
    """
    from sqlalchemy import select, update

    async with async_session_factory() as session:
        rows = await session.execute(
            select(UnresolvedImportTask.external_id)
            .where(
                UnresolvedImportTask.task_type == ImportTaskType.PROJECT_WRITE_FAILED,
                UnresolvedImportTask.status != ImportTaskStatus.RESOLVED,
            )
            .limit(REPLAY_LIMIT)
        )
        mbids = sorted({r[0] for r in rows.all()})

    if not mbids:
        return

    healed: list[str] = []
    for i in range(0, len(mbids), REPLAY_BATCH):
        batch = mbids[i:i + REPLAY_BATCH]
        try:
            await _index_derived(await derive_release_groups(batch))
            healed.extend(batch)
        except Exception:
            # derive_release_groups already re-recorded the failure; leave it pending and
            # let the next run try again rather than failing the whole sweep.
            logger.exception("replay failed for %d release group(s)", len(batch))

    if healed:
        async with async_session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(UnresolvedImportTask)
                    .where(
                        UnresolvedImportTask.task_type == ImportTaskType.PROJECT_WRITE_FAILED,
                        UnresolvedImportTask.external_id.in_(healed),
                    )
                    .values(status=ImportTaskStatus.RESOLVED)
                )
    logger.info("replay_failed_project_writes: healed %d/%d release group(s)", len(healed), len(mbids))
