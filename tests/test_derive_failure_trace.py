"""A failed project write must leave a trace (the cause of 103,426 orphan songs).

Derivation commits artists, then songs, then projects in three separate transactions. When
the third failed it took the album down but left the songs committed, recording nothing — the
gap was only found by noticing songs belonging to no project. These pin the trace.
"""
import asyncio

from app.imports.musicbrainz import derive
from app.models.tasks import ImportTaskStatus, ImportTaskType


class _Ctx:
    """Async context manager yielding `val`, or blowing up on entry."""

    def __init__(self, val=None, fail=False):
        self.val, self.fail = val, fail

    async def __aenter__(self):
        if self.fail:
            raise RuntimeError("deadlock detected")
        return self.val

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self):
        self.added = []

    def begin(self):
        return _Ctx(self)

    def add(self, obj):
        self.added.append(obj)


def _record(mbids, session=None, factory_fails=False):
    session = session or _Session()
    original = derive.async_session_factory
    derive.async_session_factory = lambda: _Ctx(session, fail=factory_fails)
    try:
        asyncio.run(derive._record_project_write_failure(mbids, RuntimeError("boom")))
    finally:
        derive.async_session_factory = original
    return session


def test_records_one_task_per_lost_release_group():
    s = _record(["rg-1", "rg-2"])
    assert [t.external_id for t in s.added] == ["rg-1", "rg-2"]


def test_task_is_typed_and_queued_for_an_admin():
    task = _record(["rg-1"]).added[0]
    assert task.task_type is ImportTaskType.PROJECT_WRITE_FAILED
    assert task.status is ImportTaskStatus.PENDING_ADMIN
    assert "RuntimeError" in task.resolution_payload["error"]


def test_nothing_recorded_when_nothing_was_lost():
    assert _record([]).added == []


def test_a_failure_while_recording_does_not_raise():
    """Losing the trace is bad; masking the caller's real exception would be worse, so the
    recorder swallows its own failure and the original error propagates from derive()."""
    _record(["rg-1"], factory_fails=True)  # must not raise
