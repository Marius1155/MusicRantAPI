"""The dump-sync ledger: plan a run, drain it safely, advance the watermark once.

Refreshing the catalog means reloading the MusicBrainz mirror from a dump and re-deriving
whatever changed. The hard part is not the deriving - `derive.py` already retries deadlocks
and records failed project writes - it is knowing what still needs doing after something
goes wrong.

The old flow detected changes, derived them, and advanced the high-water-mark in one pass.
A chunk that failed three times was logged and skipped, and the watermark advanced anyway,
so those changes were never revisited and nothing recorded that they had existed.

This separates **what changed** from **what has been applied**:

  plan   -> write every changed MBID into sync_items as PENDING
  drain  -> claim a bounded batch, derive it, mark DONE or FAILED
  finish -> when nothing is PENDING or IN_PROGRESS, advance the watermark

Failed items do NOT block the watermark; they are folded into the next run's plan. Holding
the watermark back on any failure would mean one permanently-broken release group forces
every later run to re-detect the entire delta, so the ledger keeps progress *and* loses
nothing - which the all-or-nothing version could not do at the same time.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory, mirror_session_factory
from app.imports.musicbrainz import mirror_queries as mq
from app.imports.musicbrainz.importers import ensure_import_state
from app.models.music import Label, Project
from app.models.tasks import (
    SyncItem,
    SyncItemKind,
    SyncItemStatus,
    SyncRun,
    SyncRunStatus,
)

logger = logging.getLogger(__name__)

# One 64-bit key for every dump-sync operation. Plan and drain both take it, so a scheduled
# drain cannot overlap another drain or a manual plan. Arbitrary but must never change.
ADVISORY_LOCK_KEY = 0x4D52_53594E43  # "MR SYNC"

# A claim older than this belonged to a worker that died. Derivation is idempotent, so
# handing the item to someone else costs nothing.
#
# The floor is not arbitrary: it must exceed the longest a *live* drainer can legitimately
# hold a claim, or one drainer reclaims another's in-flight batch and both derive it. Under
# Beat that ceiling is the 660s hard time limit, so anything under ~11 min is unsafe. A
# standalone drainer with DRAIN_DEADLINE_SEC=0 and large batches needs more still, which is
# why this is env-overridable rather than a constant.
STALE_CLAIM_AFTER = timedelta(minutes=int(os.getenv("STALE_CLAIM_MINUTES", "15")))

# A mirror smaller than this fraction of the previous run's counts is a truncated or
# half-finished load, not a real dump.
MIN_MIRROR_RATIO = 0.90

_INSERT_CHUNK = 5000


class SyncNotReady(Exception):
    """The mirror is not in a state worth deriving from."""


@dataclass
class PlanResult:
    run_id: int
    rg_count: int
    artist_count: int
    label_count: int
    carried_forward: int
    candidate_high_water: datetime | None


# Mutual exclusion

async def _try_lock(db: AsyncSession) -> bool:
    """Transaction-scoped advisory lock: released automatically when the transaction ends.

    Deliberately the *xact* variant. The session-scoped `pg_try_advisory_lock` leaks under
    connection pooling - it is held until the connection closes, not until the work is done,
    so a pooled connection carries the lock into whatever task picks it up next. That
    happened: one drain took the lock, the connection went back to the pool, and every
    subsequent drain backed off for hours while doing nothing and reporting success.

    The drain no longer takes this at all. Claims are already made disjoint by FOR UPDATE
    SKIP LOCKED, and derive retries deadlocks, so concurrent drains are safe by construction;
    the lock is only needed to stop two *plans* racing to create runs.
    """
    return bool(await db.scalar(select(func.pg_try_advisory_xact_lock(ADVISORY_LOCK_KEY))))


# Planning

async def _check_mirror_ready(fingerprint: dict, previous: dict | None,
                              mirror_high_water: datetime | None,
                              since: datetime | None) -> None:
    """Refuse to plan against a mirror that is empty, shrunken, or simply not reloaded.

    Stage A is a truncate-and-reload, so a sync started at the wrong moment would derive
    from a half-loaded mirror and mistake missing rows for deletions.
    """
    if mirror_high_water is None:
        raise SyncNotReady("mirror has no last_updated at all - is it loaded?")
    if since is not None and mirror_high_water <= since:
        raise SyncNotReady(
            f"mirror is not newer than the last sync (mirror {mirror_high_water.isoformat()} "
            f"<= high-water {since.isoformat()}). Reload the dump first."
        )
    for table, n in fingerprint.items():
        if not n:
            raise SyncNotReady(f"mirror table {table} is empty - load did not finish")
    if previous:
        for table, n in fingerprint.items():
            was = previous.get(table)
            if was and n < was * MIN_MIRROR_RATIO:
                raise SyncNotReady(
                    f"mirror table {table} shrank from {was:,} to {n:,} "
                    f"(<{MIN_MIRROR_RATIO:.0%}) - looks like a partial load"
                )


async def _carry_forward(db: AsyncSession) -> dict[SyncItemKind, set[str]]:
    """Items that failed in earlier runs, so a plan never drops them.

    This is the half that makes advancing the watermark safe: a failure survives as work to
    do rather than as a gap nobody can see.
    """
    rows = (await db.execute(
        select(SyncItem.kind, SyncItem.mbid)
        .join(SyncRun, SyncRun.id == SyncItem.run_id)
        .where(SyncItem.status == SyncItemStatus.FAILED,
               SyncRun.status != SyncRunStatus.DRAINING)
    )).all()
    out: dict[SyncItemKind, set[str]] = {SyncItemKind.RELEASE_GROUP: set(),
                                         SyncItemKind.ARTIST: set(),
                                         SyncItemKind.LABEL: set()}
    for kind, mbid in rows:
        out[kind].add(mbid)
    return out


async def _check_labels_backfilled(db: AsyncSession) -> None:
    """Refuse to plan until projects.label_id is populated.

    Change detection no longer has a `label` branch - a label edit is applied by
    derive_labels via projects.label_id instead of re-deriving that label's catalogue. If
    label_id is still null, that propagation reaches nothing, so a rename would be silently
    dropped and the watermark would move past it. Exactly the class of silent loss the
    ledger exists to prevent, so it is a hard stop rather than a warning.

    Run scripts/backfill_labels.py (needs the app DB scaled up) before the next plan.
    """
    # The condition is narrower than "has no label_id" on purpose. A project whose cached
    # name matches no label in our table cannot miss a rename - there is no label left to
    # rename; MusicBrainz deleted or merged it since we derived that album, and the next
    # derive will resolve it properly. Blocking on those would wedge planning forever over
    # rows that carry no risk (14 of 2,849,106 after the first backfill). What must be zero
    # is projects whose label we DO still track but never got linked to.
    linkable_but_unlinked = await db.scalar(
        select(func.count()).select_from(Project)
        .where(Project.record_label.isnot(None), Project.record_label != "",
               Project.label_id.is_(None),
               exists().where(Label.name == Project.record_label))
    )
    if linkable_but_unlinked:
        raise SyncNotReady(
            f"{linkable_but_unlinked:,} project(s) have a record_label matching a known label "
            "but no label_id. Change detection no longer re-derives albums when a label "
            "changes, so a rename would not reach them. Run scripts/backfill_labels.py first."
        )


async def plan_run() -> PlanResult:
    """Detect what changed and write it to the ledger. Idempotent per run via the unique index."""
    async with async_session_factory() as db:
        if not await _try_lock(db):
            raise SyncNotReady("another dump-sync operation holds the lock")

        open_run = await db.scalar(
            select(SyncRun).where(SyncRun.status == SyncRunStatus.DRAINING).limit(1)
        )
        if open_run is not None:
            raise SyncNotReady(
                f"run {open_run.id} is still draining; finish or fail it before planning another"
            )

        await _check_labels_backfilled(db)

        state = await ensure_import_state(db)
        since = state.last_dump_sync_at
        previous = await db.scalar(
            select(SyncRun.mirror_fingerprint)
            .where(SyncRun.status == SyncRunStatus.COMPLETED)
            .order_by(SyncRun.planned_at.desc()).limit(1)
        )

        mirror_factory = mirror_session_factory()
        async with mirror_factory() as mdb:
            fingerprint = await mq.fetch_mirror_fingerprint(mdb)
            high_water = await mq.fetch_max_last_updated(mdb)
            await _check_mirror_ready(fingerprint, previous, high_water, since)

            if since is None:
                raise SyncNotReady(
                    "no stored high-water-mark; seed ImportState.last_dump_sync_at with the "
                    "date of the dump the initial import was built from"
                )
            rg_mbids = await mq.fetch_changed_release_group_mbids(mdb, since)
            artist_mbids = await mq.fetch_changed_artist_mbids(mdb, since)
            label_mbids = await mq.fetch_changed_label_mbids(mdb, since)

        carried = await _carry_forward(db)
        rg_mbids |= carried[SyncItemKind.RELEASE_GROUP]
        artist_mbids |= carried[SyncItemKind.ARTIST]
        label_mbids |= carried[SyncItemKind.LABEL]
        carried_n = sum(len(v) for v in carried.values())

        run = SyncRun(
            status=SyncRunStatus.DRAINING, since=since, candidate_high_water=high_water,
            rg_count=len(rg_mbids), artist_count=len(artist_mbids),
            mirror_fingerprint=fingerprint,
        )
        db.add(run)
        await db.flush()

        for kind, mbids in ((SyncItemKind.RELEASE_GROUP, rg_mbids),
                            (SyncItemKind.ARTIST, artist_mbids),
                            (SyncItemKind.LABEL, label_mbids)):
            ordered = sorted(mbids)
            for i in range(0, len(ordered), _INSERT_CHUNK):
                await db.execute(
                    pg_insert(SyncItem)
                    .values([{"run_id": run.id, "kind": kind, "mbid": m}
                             for m in ordered[i:i + _INSERT_CHUNK]])
                    .on_conflict_do_nothing(index_elements=["run_id", "kind", "mbid"])
                )
        await db.commit()

        logger.info("planned run %s: %d release groups, %d artists (%d carried forward)",
                    run.id, run.rg_count, run.artist_count, carried_n)
        return PlanResult(run.id, run.rg_count, run.artist_count, len(label_mbids),
                          carried_n, high_water)


# Draining

async def reclaim_stale(db: AsyncSession, run_id: int) -> int:
    """Return long-claimed items to PENDING - their worker died mid-batch."""
    cutoff = datetime.now(timezone.utc) - STALE_CLAIM_AFTER
    res = await db.execute(
        update(SyncItem)
        .where(SyncItem.run_id == run_id,
               SyncItem.status == SyncItemStatus.IN_PROGRESS,
               SyncItem.claimed_at < cutoff)
        .values(status=SyncItemStatus.PENDING, claimed_at=None)
    )
    return res.rowcount or 0


async def claim(db: AsyncSession, run_id: int, kind: SyncItemKind,
                limit: int) -> list[tuple[int, str]]:
    """Atomically take up to `limit` pending items. Returns [(item_id, mbid)].

    FOR UPDATE SKIP LOCKED is the point: two drainers can run at once and will never be
    handed the same item, and neither blocks waiting for the other.
    """
    rows = (await db.execute(text("""
        UPDATE sync_items SET status = 'IN_PROGRESS', attempts = attempts + 1,
                              claimed_at = now()
        WHERE id IN (
            SELECT id FROM sync_items
            WHERE run_id = :run AND kind = :kind AND status = 'PENDING'
            ORDER BY id LIMIT :lim
            FOR UPDATE SKIP LOCKED
        )
        RETURNING id, mbid
    """), {"run": run_id, "kind": kind.value, "lim": limit})).all()
    return [(r[0], r[1]) for r in rows]


async def settle(db: AsyncSession, item_ids: list[int], ok: bool, error: str = "") -> None:
    if not item_ids:
        return
    await db.execute(
        update(SyncItem).where(SyncItem.id.in_(item_ids)).values(
            status=SyncItemStatus.DONE if ok else SyncItemStatus.FAILED,
            last_error="" if ok else error[:2000],
            claimed_at=None,
        )
    )


async def open_run_id(db: AsyncSession) -> int | None:
    return await db.scalar(
        select(SyncRun.id).where(SyncRun.status == SyncRunStatus.DRAINING)
        .order_by(SyncRun.planned_at).limit(1)
    )


async def remaining(db: AsyncSession, run_id: int) -> tuple[int, int, int]:
    """(pending, in_progress, failed) for the run."""
    rows = (await db.execute(
        select(SyncItem.status, func.count())
        .where(SyncItem.run_id == run_id).group_by(SyncItem.status)
    )).all()
    by = {s: n for s, n in rows}
    return (by.get(SyncItemStatus.PENDING, 0),
            by.get(SyncItemStatus.IN_PROGRESS, 0),
            by.get(SyncItemStatus.FAILED, 0))


async def finalize_if_drained(db: AsyncSession, run_id: int) -> bool:
    """Advance the watermark and close the run, but only once nothing is outstanding.

    FAILED items deliberately do not hold this up - they are re-planned next run. What must
    never happen is advancing while work is still PENDING or IN_PROGRESS, because those
    changes would then sit before the new watermark and never be detected again.
    """
    pending, in_progress, failed = await remaining(db, run_id)
    if pending or in_progress:
        return False

    run = await db.get(SyncRun, run_id)
    if run is None:
        return False
    if run.candidate_high_water is not None:
        state = await ensure_import_state(db)
        state.last_dump_sync_at = run.candidate_high_water
    run.status = SyncRunStatus.COMPLETED
    run.finished_at = datetime.now(timezone.utc)
    if failed:
        run.notes = f"{failed} item(s) failed; carried into the next run"
    await db.commit()

    logger.info("run %s complete; high-water-mark -> %s (%d failed, carried forward)",
                run_id, run.candidate_high_water, failed)
    return True
