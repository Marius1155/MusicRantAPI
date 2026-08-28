"""An unverified signup holds a username hostage until it is pruned (audit "problem 7").

Asserts on the emitted statements rather than a live DB (same fake-session approach as
test_counters). The regressions these guard against are the two that would actually hurt:
pruning a real social account, and pruning a signup that still has time to verify.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.dialects import postgresql

from app.core.config import settings
from app.workers import account_tasks


class _FakeResult:
    def __init__(self, ids):
        self._ids = ids

    def scalars(self):
        return self

    def all(self):
        return self._ids


class _Capture:
    """Stands in for AsyncSession: records statements, returns canned id batches."""

    def __init__(self, batches):
        self.batches = list(batches)
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        if self.batches and str(stmt).lstrip().upper().startswith("SELECT"):
            return _FakeResult(self.batches.pop(0))
        return _FakeResult([])

    async def commit(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _sql(stmt) -> str:
    return str(
        stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).replace("\n", " ")


def _run(batches):
    cap = _Capture(batches)
    account_tasks.async_session_factory = lambda: cap
    asyncio.run(account_tasks._prune_unverified_accounts())
    return cap, [_sql(s) for s in cap.stmts]


def test_only_unverified_rows_are_selected():
    _, sql = _run([[]])
    assert "users.is_verified IS false" in sql[0]


def test_social_accounts_are_never_pruned():
    """is_verified is set from the provider, so an unverified social row is a real account."""
    _, sql = _run([[]])
    assert "users.google_sub IS NULL" in sql[0]
    assert "users.apple_sub IS NULL" in sql[0]


def test_soft_deleted_rows_are_left_to_the_other_job():
    _, sql = _run([[]])
    assert "users.deleted_at IS NULL" in sql[0]


def test_cutoff_is_the_configured_grace_window():
    _, sql = _run([[]])
    expected = datetime.now(timezone.utc) - timedelta(
        hours=settings.UNVERIFIED_ACCOUNT_GRACE_HOURS
    )
    # the literal-bound timestamp should sit within a second of the computed cutoff
    stamp = sql[0].split("users.created_at <")[1].strip().strip("'").split("'")[0]
    parsed = datetime.fromisoformat(stamp)
    assert abs((parsed - expected).total_seconds()) < 5


def test_default_grace_window_is_48_hours():
    assert settings.UNVERIFIED_ACCOUNT_GRACE_HOURS == 48


def test_deletes_the_selected_ids_and_stops_on_a_short_batch():
    _, sql = _run([[1, 2, 3]])
    deletes = [s for s in sql if s.startswith("DELETE")]
    assert len(deletes) == 1
    assert "users.id IN (1, 2, 3)" in deletes[0]


def test_empty_pass_deletes_nothing():
    _, sql = _run([[]])
    assert not [s for s in sql if s.startswith("DELETE")]


def test_full_batch_keeps_going_until_drained():
    full = list(range(account_tasks._PRUNE_BATCH))
    _, sql = _run([full, [999]])
    deletes = [s for s in sql if s.startswith("DELETE")]
    assert len(deletes) == 2
