"""Phase 2 fan-out invariants, exercised against a tiny in-memory fake Redis (sorted-set
semantics + pipeline). Covers: only-active push + cap trim (_push_to_existing) and the
reverse `fans` index reconciliation (_write_affinity_cache)."""
import asyncio

import pytest

from app.core import feed_keys
from app.workers import feed_tasks


class FakeRedis:
    def __init__(self):
        self.z: dict[str, dict[str, float]] = {}
        self.ttls: dict[str, int] = {}

    async def exists(self, key):
        return 1 if key in self.z else 0

    async def zadd(self, key, mapping):
        d = self.z.setdefault(key, {})
        for m, s in mapping.items():
            d[m] = float(s)
        return len(mapping)

    def _ordered(self, key, rev):
        d = self.z.get(key, {})
        return [m for m, _ in sorted(d.items(), key=lambda kv: kv[1], reverse=rev)]

    async def zrange(self, key, start, end):
        return self._slice(self._ordered(key, False), start, end)

    async def zrevrange(self, key, start, end):
        return self._slice(self._ordered(key, True), start, end)

    @staticmethod
    def _slice(ordered, start, end):
        n = len(ordered)
        e = end if end >= 0 else n + end
        return ordered[start:e + 1]

    async def zrem(self, key, *members):
        d = self.z.get(key, {})
        for m in members:
            d.pop(m, None)
        return 0

    async def zremrangebyrank(self, key, start, end):
        d = self.z.get(key)
        if not d:
            return 0
        ordered = self._ordered(key, False)  # ascending by score
        n = len(ordered)
        s = start if start >= 0 else n + start
        e = end if end >= 0 else n + end
        for m in ordered[s:e + 1]:
            d.pop(m, None)
        return 0

    async def expire(self, key, ttl):
        self.ttls[key] = ttl
        return 1

    async def delete(self, *keys):
        for k in keys:
            self.z.pop(k, None)
        return 0

    def pipeline(self, transaction=True):
        return FakePipe(self)


class FakePipe:
    def __init__(self, r):
        self.r = r
        self.ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __getattr__(self, name):
        def queue(*args, **kw):
            self.ops.append((name, args, kw))
            return self
        return queue

    async def execute(self):
        res = [await getattr(self.r, name)(*args, **kw) for name, args, kw in self.ops]
        self.ops = []
        return res


@pytest.fixture
def fake_redis(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(feed_tasks, "redis", r)
    return r


def test_push_only_to_existing_feeds(fake_redis):
    fake_redis.z[feed_keys.primary(1)] = {"old": 1.0}   # active follower
    # follower 2 has no materialized feed -> skipped
    keys = [feed_keys.primary(1), feed_keys.primary(2)]
    pushed = asyncio.run(
        feed_tasks._push_to_existing(keys, member="99", score=100.0, cap=800, ttl=60)
    )
    assert pushed == 1
    assert "99" in fake_redis.z[feed_keys.primary(1)]
    assert feed_keys.primary(2) not in fake_redis.z


def test_push_trims_to_cap_keeping_highest_scores(fake_redis):
    key = feed_keys.primary(5)
    fake_redis.z[key] = {"a": 1.0, "b": 2.0, "c": 3.0}
    asyncio.run(feed_tasks._push_to_existing([key], member="d", score=4.0, cap=3, ttl=60))
    members = set(fake_redis.z[key])
    assert members == {"b", "c", "d"}  # lowest-scored "a" trimmed; cap respected
    assert fake_redis.ttls[key] == 60


def test_affinity_cache_reconciles_fans_index(fake_redis):
    # user 1 previously had {2,3} in its top set; both list user 1 as a fan
    fake_redis.z[feed_keys.affinity_scores(1)] = {"2": 0.5, "3": 0.4}
    fake_redis.z[feed_keys.fans(2)] = {"1": 0.5}
    fake_redis.z[feed_keys.fans(3)] = {"1": 0.4}

    # new top set is {2,4}: 4 is added, 3 dropped, 2 stays
    asyncio.run(feed_tasks._write_affinity_cache(1, {"2": 0.6, "4": 0.7}))

    assert set(fake_redis.z[feed_keys.affinity_scores(1)]) == {"2", "4"}
    assert "1" in fake_redis.z[feed_keys.fans(4)]      # added
    assert "1" not in fake_redis.z.get(feed_keys.fans(3), {})  # removed
    assert "1" in fake_redis.z[feed_keys.fans(2)]      # untouched, still a fan
