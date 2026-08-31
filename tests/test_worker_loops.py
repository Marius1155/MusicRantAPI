"""Pooled clients must not outlive the loop that opened them.

Celery's run_async gives every task a fresh asyncio.run() loop. Both asyncpg and
redis.asyncio bind a pooled connection to the loop that opened it, so anything left pooled
kills the *next* task with "got Future attached to a different loop". Redis was missed
originally and refresh_global_hot_posts failed every 30 minutes in production because of it.
"""
import asyncio

import pytest

from app.workers import celery_app


def test_run_async_disposes_both_pools(monkeypatch):
    disposed = []
    monkeypatch.setattr("app.core.database.dispose_engines", _record(disposed, "db"))
    monkeypatch.setattr("app.core.redis.dispose_redis", _record(disposed, "redis"))

    async def work():
        pass

    celery_app.run_async(work())
    assert disposed == ["db", "redis"]


def test_redis_is_disposed_even_when_the_db_dispose_fails(monkeypatch):
    """A failure draining one pool must not strand the other on a dead loop."""
    disposed = []

    async def boom():
        raise RuntimeError("engine already gone")

    monkeypatch.setattr("app.core.database.dispose_engines", boom)
    monkeypatch.setattr("app.core.redis.dispose_redis", _record(disposed, "redis"))

    async def work():
        pass

    with pytest.raises(RuntimeError):
        celery_app.run_async(work())
    assert disposed == ["redis"]


def test_the_task_result_is_not_swallowed_by_disposal(monkeypatch):
    monkeypatch.setattr("app.core.database.dispose_engines", _record([], "db"))
    monkeypatch.setattr("app.core.redis.dispose_redis", _record([], "redis"))

    async def work():
        raise ValueError("task failed")

    with pytest.raises(ValueError, match="task failed"):
        celery_app.run_async(work())


def _record(sink, name):
    async def _dispose():
        sink.append(name)
    return _dispose
