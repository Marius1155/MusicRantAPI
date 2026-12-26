from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

from app.core.config import settings
from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.imports.musicbrainz.derive import derive_artists, derive_release_groups
from app.imports.musicbrainz.importers import ensure_import_state
from app.imports.musicbrainz.incremental import (
    derive_labels,
    get_artist_names,
    refresh_artist_search_text,
)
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
    if not meili.enabled() and not indexing.backlog_enabled():
        return
    # Only what really changed: on a refresh most re-derived rows are identical, and their
    # documents are already correct.
    async with async_session_factory() as db:
        for content_type, ids in (
            ("artists", result.changed_artist_ids),
            ("projects", result.changed_project_ids),
            ("songs", result.changed_song_ids),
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

# A tick claims small batches in a loop until its deadline, rather than one big batch.
#
# One 200-release-group batch measured 365-390s on the db.t4g.micro and sometimes blew past
# the 600s task limit entirely - and a killed tick settles nothing, so its claimed items sat
# IN_PROGRESS until the stale reclaim returned them half an hour later. The ledger churned
# without advancing. Small batches inside a deadline mean every tick exits cleanly having
# banked whatever it finished.
#
# Env-overridable because the right sizes depend entirely on the hardware. The defaults are
# sized for the db.t4g.micro that Beat drains against; a bulk backfill run from an in-region
# EC2 against a scaled-up mirror wants far larger batches and no deadline at all, and that
# run should not need a code change to get them.
DRAIN_RG_BATCH = int(os.getenv("DRAIN_RG_BATCH", "40"))
DRAIN_ARTIST_BATCH = int(os.getenv("DRAIN_ARTIST_BATCH", "100"))
# Labels are one row update each, so they can go in far bigger slices.
DRAIN_LABEL_BATCH = int(os.getenv("DRAIN_LABEL_BATCH", "2000"))
# Exit before the 280s Beat expiry so the next tick is never dropped, and far short of the
# 600s soft limit so a tick is never killed mid-batch. 0 disables the deadline, for a
# standalone drainer that is not running under Beat's schedule or Celery's time limits.
DRAIN_DEADLINE_SEC = int(os.getenv("DRAIN_DEADLINE_SEC", "210"))


@celery_app.task(
    name="app.workers.import_tasks.drain_sync_ledger",
    soft_time_limit=600,   # 10 min: raises inside the task so it can unwind
    time_limit=660,        # hard kill 60s later if it ignores that
)
def drain_sync_ledger() -> None:
    """Apply one bounded slice of the open dump-sync run, then exit.

    Scheduled rather than long-running on purpose. A multi-hour task would be killed by any
    deploy and would have to start over; a short tick that claims durable work is resumable
    by construction - whatever it does not finish is simply still PENDING next time.

    The time limits are not decoration. This worker runs with prefetch=1 and acks_late, so a
    single wedged task blocks *everything* on the queue - push notifications, feed fan-out,
    search indexing. One drain hung for nine hours and froze all of it. Being killed is safe:
    claimed items stay IN_PROGRESS and are reclaimed as stale, which is exactly the recovery
    the ledger was designed for.
    """
    run_async(_drain_sync_ledger())


async def _drain_sync_ledger() -> None:
    from app.models.tasks import SyncItemKind
    from app.services import dump_sync

    async with async_session_factory() as db:
        # No advisory lock here. Claims are made disjoint by FOR UPDATE SKIP LOCKED and
        # derive already retries deadlocks, so two drains are safe to overlap. Taking a
        # session-scoped lock here was worse than useless: it leaked into the connection
        # pool and silently disabled every subsequent drain.
        run_id = await dump_sync.open_run_id(db)
        if run_id is None:
            return

        reclaimed = await dump_sync.reclaim_stale(db, run_id)
        if reclaimed:
            logger.info("run %s: reclaimed %d stale claim(s)", run_id, reclaimed)
            await db.commit()

        deadline = time.monotonic() + DRAIN_DEADLINE_SEC if DRAIN_DEADLINE_SEC else None
        did_work = False
        while deadline is None or time.monotonic() < deadline:
            rgs = await dump_sync.claim(db, run_id, SyncItemKind.RELEASE_GROUP, DRAIN_RG_BATCH)
            artists = await dump_sync.claim(db, run_id, SyncItemKind.ARTIST, DRAIN_ARTIST_BATCH)
            labels = await dump_sync.claim(db, run_id, SyncItemKind.LABEL, DRAIN_LABEL_BATCH)
            await db.commit()   # publish the claims before the slow work starts
            if not rgs and not artists and not labels:
                break
            did_work = True
            if rgs:
                await _apply_items(db, rgs, _derive_rgs)
            if artists:
                await _apply_items(db, artists, _derive_artists_only)
            if labels:
                await _apply_items(db, labels, _derive_labels_only)
            await db.commit()   # bank this batch before starting the next

        if not did_work:
            if await dump_sync.finalize_if_drained(db, run_id):
                await _reconcile_index(run_id)


async def _derive_rgs(mbids: list[str]) -> None:
    await _index_derived(await derive_release_groups(mbids))


async def _derive_artists_only(mbids: list[str]) -> None:
    """Re-derive artists, then propagate any rename into their catalog's search_text.

    An artist's name is embedded in every one of their albums' and songs' search_text, so a
    rename that is not propagated leaves the whole back catalogue searchable only under the
    old name. The old script did this once per run; doing it per batch keeps the behaviour
    while making each batch independently resumable.
    """
    before = await get_artist_names(mbids)
    artist_ids = await derive_artists(mbids, only_changed=True)
    after = await get_artist_names(mbids)

    renamed = [g for g in mbids if g in before and before[g] != after.get(g)]
    if renamed:
        projects, songs = await refresh_artist_search_text(renamed)
        logger.info("%d artist rename(s): refreshed %d project(s), %d song(s)",
                    len(renamed), projects, songs)

    if artist_ids and (meili.enabled() or indexing.backlog_enabled()):
        async with async_session_factory() as db:
            await indexing.best_effort(indexing.sync_catalog(db, "artists", artist_ids))


async def _derive_labels_only(mbids: list[str]) -> None:
    """Apply changed labels: upsert the row and propagate a rename to its albums.

    Deliberately cheap. This is what replaced the `label` branch of release-group change
    detection, which re-derived every album on a changed label - half of the 2026-09-07 run -
    to update one cached string.
    """
    await derive_labels(mbids)



async def _apply_items(db, items: list[tuple[int, str]], fn) -> None:
    """Derive one claimed batch, isolating a poison item from the rest of it.

    The batch is tried whole first, because deriving 200 release groups together is far
    cheaper than 200 separate passes over the mirror. If that raises, the batch is bisected
    and each half retried, down to single items - so a single bad release group is the only
    thing marked FAILED.

    Failing the whole batch was measurably wrong: two release groups whose merge target we
    already held took 400 items down with them, and every one of those 398 innocent items
    then had to wait for a future run to be retried.
    """
    from app.services import dump_sync

    async def apply(chunk: list[tuple[int, str]]) -> None:
        ids = [i for i, _ in chunk]
        try:
            await fn([m for _, m in chunk])
            await dump_sync.settle(db, ids, ok=True)
            # Commit per settled chunk, not once at the end of the batch. The settle writes
            # are session-local until they commit, so a task killed at the hard time limit
            # used to roll back every item it had finished - 600s of derivation banked as
            # nothing, with the claims stranded until the stale reclaim. Committing here
            # means whatever completed stays completed, however the tick ends.
            await db.commit()
        except Exception as exc:
            # The derive ran in its own session, but a failure mid-flush can still leave this
            # one needing a rollback before it will accept the settle. Nothing committed is
            # lost - every settled chunk was already committed above.
            await db.rollback()
            if len(chunk) == 1:
                # Genuinely this item. FAILED is not a dead end - the next plan folds it back
                # in; the point is that it is written down rather than silently skipped.
                logger.warning("drain: item %s failed: %s", chunk[0][1], exc)
                await dump_sync.settle(db, ids, ok=False, error=f"{type(exc).__name__}: {exc}")
                await db.commit()
                return
            mid = len(chunk) // 2
            await apply(chunk[:mid])
            await apply(chunk[mid:])

    await apply(items)


async def _reconcile_index(run_id: int) -> None:
    """Re-sync everything this run touched into the search index.

    Index writes during derivation are best-effort, so a Meilisearch outage mid-run drops
    them silently. The ledger already lists exactly what changed, so repairing the drift is
    just replaying that list - without it the index diverges from Postgres permanently.
    """
    if not meili.enabled():
        return
    from sqlalchemy import select as sa_select

    from app.models.music import Project
    from app.models.tasks import SyncItem, SyncItemKind, SyncItemStatus

    async with async_session_factory() as db:
        mbids = (await db.execute(
            sa_select(SyncItem.mbid).where(
                SyncItem.run_id == run_id,
                SyncItem.kind == SyncItemKind.RELEASE_GROUP,
                SyncItem.status == SyncItemStatus.DONE,
            )
        )).scalars().all()
        for i in range(0, len(mbids), 1000):
            ids = (await db.execute(
                sa_select(Project.id).where(Project.release_group_mbid.in_(mbids[i:i + 1000]))
            )).scalars().all()
            await indexing.best_effort(indexing.sync_catalog(db, "projects", ids))
    logger.info("run %s: reconciled the search index for %d release group(s)", run_id, len(mbids))


@celery_app.task(name="app.workers.import_tasks.process_mb_replication")
def process_mb_replication() -> None:
    """Legacy hook kept so any queued message still resolves. The dump sync is now the
    ledger: plan with scripts/sync_from_dump.py --plan, then drain_sync_ledger applies it."""
    logger.info("process_mb_replication: superseded by drain_sync_ledger")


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
