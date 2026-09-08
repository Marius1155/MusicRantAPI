"""Dump-sync ledger: the rules that decide whether a change can be lost.

The bug this exists to prevent was silent. A chunk that failed three times was logged and
skipped while the high-water-mark advanced past it, so those changes were never revisited and
nothing recorded that they had existed. These pin the two halves of the fix - the watermark
only moves when nothing is outstanding, and a failure survives as work rather than as a gap -
plus the guards that stop a run against a half-loaded mirror.
"""
import asyncio

import pytest

from app.services import dump_sync
from app.services.dump_sync import SyncNotReady


def _ready(**kw):
    """Arguments describing a healthy mirror, individually overridable."""
    from datetime import datetime, timezone
    base = dict(
        fingerprint={"release_group": 4_326_646, "recording": 39_009_940, "artist": 2_887_238},
        previous={"release_group": 4_300_000, "recording": 38_900_000, "artist": 2_880_000},
        mirror_high_water=datetime(2026, 9, 1, tzinfo=timezone.utc),
        since=datetime(2026, 5, 30, tzinfo=timezone.utc),
    )
    return {**base, **kw}


def _check(**kw):
    a = _ready(**kw)
    return asyncio.run(dump_sync._check_mirror_ready(
        a["fingerprint"], a["previous"], a["mirror_high_water"], a["since"]))


# --- mirror readiness guard ------------------------------------------------

def test_a_freshly_reloaded_mirror_passes():
    _check()   # must not raise


def test_a_mirror_that_was_never_reloaded_is_refused():
    """max(last_updated) not newer than the watermark means the dump was not loaded, so a
    plan would find nothing changed and then advance the watermark over a no-op."""
    from datetime import datetime, timezone
    with pytest.raises(SyncNotReady, match="not newer"):
        _check(mirror_high_water=datetime(2026, 5, 30, tzinfo=timezone.utc))


def test_an_empty_table_is_refused():
    # Stage A truncates before it loads. Deriving mid-load would read absent rows as deletions.
    with pytest.raises(SyncNotReady, match="empty"):
        _check(fingerprint={"release_group": 0, "recording": 39_009_940, "artist": 2_887_238})


def test_a_half_loaded_mirror_is_refused():
    """Non-zero but far smaller than last time - a load that was interrupted part-way."""
    with pytest.raises(SyncNotReady, match="shrank"):
        _check(fingerprint={"release_group": 100_000, "recording": 39_009_940,
                            "artist": 2_887_238})


def test_normal_growth_is_not_mistaken_for_a_partial_load():
    _check(fingerprint={"release_group": 4_400_000, "recording": 39_500_000,
                        "artist": 2_900_000})


def test_a_small_dip_is_tolerated():
    # MusicBrainz merges entities, so counts legitimately fall a little between dumps.
    _check(fingerprint={"release_group": 4_200_000, "recording": 38_500_000,
                        "artist": 2_850_000})


def test_the_first_ever_run_has_no_previous_fingerprint_to_compare():
    _check(previous=None)


def test_a_mirror_with_no_last_updated_at_all_is_refused():
    with pytest.raises(SyncNotReady, match="not loaded|no last_updated"):
        _check(mirror_high_water=None)


# --- watermark policy ------------------------------------------------------
# finalize_if_drained is the single place that decides whether a change can be lost.

class _FakeDB:
    def __init__(self, counts, run=None):
        self._counts, self._run, self.committed = counts, run, False

    async def execute(self, *_a, **_kw):
        from types import SimpleNamespace
        return SimpleNamespace(all=lambda: self._counts)

    async def get(self, _model, _id):
        return self._run

    async def commit(self):
        self.committed = True


class _Run:
    def __init__(self, hw="2026-09-01"):
        from app.models.tasks import SyncRunStatus
        self.candidate_high_water, self.status = hw, SyncRunStatus.DRAINING
        self.finished_at, self.notes = None, ""


def _counts(pending=0, in_progress=0, done=0, failed=0):
    from app.models.tasks import SyncItemStatus as S
    return [(S.PENDING, pending), (S.IN_PROGRESS, in_progress),
            (S.DONE, done), (S.FAILED, failed)]


def test_the_watermark_does_not_advance_while_work_is_pending():
    """The whole bug in one assertion: advancing here would put unapplied changes behind the
    watermark, where change detection can never find them again."""
    db = _FakeDB(_counts(pending=5, done=100), _Run())
    assert asyncio.run(dump_sync.finalize_if_drained(db, 1)) is False
    assert not db.committed


def test_the_watermark_does_not_advance_while_an_item_is_in_flight():
    db = _FakeDB(_counts(in_progress=1, done=100), _Run())
    assert asyncio.run(dump_sync.finalize_if_drained(db, 1)) is False


def test_the_watermark_advances_once_everything_is_settled():
    run = _Run()
    db = _FakeDB(_counts(done=100), run)
    assert asyncio.run(dump_sync.finalize_if_drained(db, 1)) is True
    from app.models.tasks import SyncRunStatus
    assert run.status == SyncRunStatus.COMPLETED


def test_failures_do_not_block_the_watermark():
    """Deliberate. Holding it back on any failure means one permanently-broken release group
    forces every later run to re-detect the entire delta; the failures are carried into the
    next plan instead, so progress and completeness both hold."""
    run = _Run()
    db = _FakeDB(_counts(done=90, failed=10), run)
    assert asyncio.run(dump_sync.finalize_if_drained(db, 1)) is True
    assert "10 item(s) failed" in run.notes


def test_a_run_with_no_candidate_watermark_still_closes():
    run = _Run(hw=None)
    db = _FakeDB(_counts(done=3), run)
    assert asyncio.run(dump_sync.finalize_if_drained(db, 1)) is True


# --- configuration ---------------------------------------------------------

def test_the_advisory_lock_key_is_fixed():
    """Plan and drain must contend on the same key; changing it would let two runs overlap
    and deadlock on the shared artist rows."""
    assert dump_sync.ADVISORY_LOCK_KEY == 0x4D52_53594E43


def test_stale_claims_are_reclaimed_well_after_a_drain_tick():
    # Beat ticks every 5 minutes; the timeout must be comfortably longer or a slow-but-alive
    # worker would have its items handed to someone else mid-batch.
    assert dump_sync.STALE_CLAIM_AFTER.total_seconds() >= 15 * 60


def test_the_lock_is_transaction_scoped_not_session_scoped():
    """A session-scoped advisory lock leaks under connection pooling: it is held until the
    connection closes, not until the work finishes, so a pooled connection carries it into
    whatever task picks it up next. That is not theoretical - it silently disabled every
    drain for three hours while each one logged success."""
    import inspect
    src = inspect.getsource(dump_sync._try_lock)
    assert "pg_try_advisory_xact_lock" in src
    assert "pg_try_advisory_lock(" not in src


def test_the_drain_does_not_take_the_advisory_lock():
    """Claims are already disjoint via FOR UPDATE SKIP LOCKED and derive retries deadlocks,
    so the drain needs no lock - and taking one was actively harmful."""
    import inspect

    from app.workers import import_tasks
    src = inspect.getsource(import_tasks._drain_sync_ledger)
    assert "_try_lock" not in src


# --- failure isolation -----------------------------------------------------

def test_one_poison_item_does_not_fail_its_whole_batch():
    """Two release groups whose merge target we already held marked 400 ledger items FAILED,
    so 398 innocent ones had to wait for a future run. The batch is bisected instead."""
    import asyncio as aio

    from app.workers import import_tasks

    settled = {}
    committed = []

    class _DB:
        async def commit(self):
            # Snapshot what is durable at each commit point.
            committed.append(dict(settled))

        async def rollback(self):
            pass

    async def fake_settle(db, ids, ok, error=""):
        for i in ids:
            settled[i] = ok

    async def fn(mbids):
        if "poison" in mbids:
            raise ValueError("bad release group")

    import app.services.dump_sync as ds
    real = ds.settle
    ds.settle = fake_settle
    try:
        items = [(1, "a"), (2, "b"), (3, "poison"), (4, "d")]
        aio.run(import_tasks._apply_items(_DB(), items, fn))
    finally:
        ds.settle = real

    assert settled == {1: True, 2: True, 3: False, 4: True}, settled
    # Every settled chunk must be committed as it completes, not banked up for one commit
    # at the end of the batch. A tick killed at the hard time limit used to roll back
    # everything it had finished, so 600s of derivation landed as nothing and the claims
    # stranded until the stale reclaim.
    assert committed, "nothing was committed - a killed tick would lose the whole batch"
    assert committed[-1] == settled, committed[-1]
    assert any(c.get(1) and 4 not in c for c in committed), (
        f"early items were not durable before the batch finished: {committed}"
    )


def test_the_drain_is_time_limited_so_it_cannot_wedge_the_worker():
    """prefetch=1 + acks_late means one stuck task blocks push notifications, feed fan-out
    and search indexing too. One drain hung for nine hours and froze all of it."""
    from app.workers.celery_app import celery_app
    celery_app.loader.import_default_modules()
    t = celery_app.tasks["app.workers.import_tasks.drain_sync_ledger"]
    assert t.soft_time_limit and t.soft_time_limit <= 900
    assert t.time_limit and t.time_limit > t.soft_time_limit


def test_a_tick_exits_before_beat_expiry_and_the_task_time_limit():
    """A tick that overruns is worse than a short one: it gets killed, settles nothing, and
    its claimed items sit IN_PROGRESS until the stale reclaim frees them half an hour later.
    Measured 200-release-group batches at 365-390s, some exceeding the 600s limit outright."""
    from app.workers import import_tasks
    from app.workers.celery_app import celery_app

    celery_app.loader.import_default_modules()
    beat = celery_app.conf.beat_schedule["drain-sync-ledger"]
    task = celery_app.tasks["app.workers.import_tasks.drain_sync_ledger"]

    assert import_tasks.DRAIN_DEADLINE_SEC < beat["options"]["expires"], \
        "a tick must finish before the next one expires, or ticks get dropped"
    assert import_tasks.DRAIN_DEADLINE_SEC < task.soft_time_limit, \
        "a tick must finish before it is killed mid-batch"


def test_batches_are_small_enough_to_bank_progress_often():
    """The deadline only helps if a batch fits inside it several times over - one giant
    batch would still be cut off with nothing settled."""
    from app.workers import import_tasks
    assert import_tasks.DRAIN_RG_BATCH <= 50


# --- label normalisation ----------------------------------------------------

def test_change_detection_no_longer_fans_out_from_the_label_table():
    """A label's own attributes changing must not drag its whole catalogue in.

    Measured on the 2026-09-07 run: the `label` branch alone accounted for 538,969 of
    1,088,374 release groups - half the work - to update one cached string. `release_label`
    must stay, because that is the album moving to a different label.
    """
    import inspect

    from app.imports.musicbrainz import mirror_queries as mq

    src = inspect.getsource(mq.fetch_changed_release_group_mbids)
    assert "FROM label l" not in src, "the label fan-out branch is back"
    assert "release_label rl" in src, "release_label must stay - that association does matter"


def test_labels_are_keyed_on_the_mbid_not_the_name():
    """Identity has to survive a rename, or a renamed label looks new and every album on it
    needs re-deriving - the exact fan-out this table removes."""
    from app.models.music import Label

    assert Label.__table__.c.musicbrainz_id.unique is True
    assert not Label.__table__.c.name.unique


def test_planning_refuses_while_a_known_label_is_unlinked():
    """With the label branch gone, a rename propagates through projects.label_id. If that is
    null the propagation reaches nothing and the change is silently lost as the watermark
    moves past it - so planning must hard-stop rather than warn."""
    import asyncio as aio

    from app.services import dump_sync

    class _DB:
        async def scalar(self, *_a, **_kw):
            return 1234        # projects with a record_label but no label_id

    try:
        aio.run(dump_sync._check_labels_backfilled(_DB()))
    except dump_sync.SyncNotReady as exc:
        assert "backfill_labels" in str(exc)
    else:
        raise AssertionError("planning should refuse while label_id is unpopulated")


def test_planning_proceeds_once_everything_is_linked():
    import asyncio as aio

    from app.services import dump_sync

    class _DB:
        async def scalar(self, *_a, **_kw):
            return 0

    aio.run(dump_sync._check_labels_backfilled(_DB()))   # must not raise


def test_the_guard_ignores_projects_whose_label_no_longer_exists():
    """A cached name matching no label we track cannot miss a rename - there is no label left
    to rename. 14 of 2,849,106 projects were in that state after the first backfill
    (MusicBrainz deleted or merged those labels); blocking on them would wedge planning
    forever over rows that carry no risk. The guard must test 'linkable but unlinked', not
    'unlinked'.
    """
    import inspect

    from app.services import dump_sync

    src = inspect.getsource(dump_sync._check_labels_backfilled)
    assert "exists()" in src and "Label.name == Project.record_label" in src, (
        "the guard must only count projects whose label we still track"
    )
