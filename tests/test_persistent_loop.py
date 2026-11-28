"""D12: with CELERY_PERSISTENT_LOOP on, consecutive tasks in a worker process reuse one
event loop and its Postgres/Redis connections; a failed task, a long idle gap or a fork
starts clean. Against the bench Postgres and Redis; skipped without them."""
import asyncio
import os

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

import app.core.database as database
import app.core.redis as core_redis
from app.core.config import settings
from app.workers import celery_app as worker

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6399/15")


@pytest.fixture
def live(monkeypatch):
    async def reachable():
        e, r = create_async_engine(DB_URL), Redis.from_url(REDIS_URL)
        try:
            async with e.connect() as c:
                await c.execute(text("SELECT 1"))
            return await r.ping()
        except Exception:
            return False
        finally:
            await e.dispose()
            await r.aclose()
    if not asyncio.run(reachable()):
        pytest.skip("bench Postgres/Redis not reachable")
    monkeypatch.setattr(database, "engine", create_async_engine(DB_URL, pool_pre_ping=True))
    monkeypatch.setattr(core_redis, "redis", Redis.from_url(REDIS_URL, decode_responses=True))
    monkeypatch.setattr(settings, "CELERY_PERSISTENT_LOOP", True)
    worker._loop, worker._loop_pid, worker._loop_idle_since = None, None, 0.0
    yield
    if worker._loop is not None and not worker._loop.is_closed():
        worker._discard_loop(worker._loop)
    worker._loop_idle_since = 0.0


def _ids() -> dict:
    seen = {}

    async def task():
        async with database.engine.connect() as c:
            seen["pg"] = (await c.execute(text("SELECT pg_backend_pid()"))).scalar()
        seen["redis"] = await core_redis.redis.client_id()
        seen["loop"] = id(asyncio.get_running_loop())

    worker.run_async(task())
    return seen


def test_consecutive_tasks_share_loop_and_connections(live):
    a, b = _ids(), _ids()
    assert a == b


def test_off_means_fresh_connections_every_task(live, monkeypatch):
    monkeypatch.setattr(settings, "CELERY_PERSISTENT_LOOP", False)
    a, b = _ids(), _ids()
    assert a["pg"] != b["pg"] and a["redis"] != b["redis"]


def test_a_failed_task_resets_everything(live):
    a = _ids()

    async def boom():
        async with database.engine.connect() as c:
            await c.execute(text("SELECT 1"))
        raise RuntimeError("task failed")

    with pytest.raises(RuntimeError, match="task failed"):
        worker.run_async(boom())
    b = _ids()
    assert a["pg"] != b["pg"] and a["redis"] != b["redis"]


def test_leftover_background_work_is_cancelled(live):
    state = {}

    async def straggler():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    async def task():
        asyncio.get_running_loop().create_task(straggler())

    worker.run_async(task())
    assert state.get("cancelled") is True
    assert not [t for t in asyncio.all_tasks(worker._loop) if not t.done()]


def test_long_idle_gap_reconnects_redis_only(live, monkeypatch):
    a = _ids()
    monkeypatch.setattr(worker, "_loop_idle_since", worker._loop_idle_since - 120)
    b = _ids()
    assert a["pg"] == b["pg"] and a["redis"] != b["redis"]


def test_a_forked_child_gets_its_own_loop(live, monkeypatch):
    a = _ids()
    first_loop = worker._loop
    monkeypatch.setattr(worker, "_loop_pid", -1)  # as if this process were a fresh fork
    worker._persistent_loop()
    assert worker._loop is not first_loop
    first_loop.close()
