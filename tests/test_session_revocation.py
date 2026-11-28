"""D3: revoking sessions reaches access tokens already issued, and their sockets.

The SQL tests run against the bench Postgres (`docker compose -f bench/docker-compose.yml up -d`,
migrated to head) and are skipped without it. They touch one existing user and reset it.
"""
import asyncio
import os
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.services.sessions as sessions
from app.api.auth import get_current_user, get_current_user_optional
from app.core.security import create_access_token
from app.services.sessions import access_token_revoked
from app.ws import ConnectionManager

BENCH_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"
)


def _user(revoked_at=None, revoked=None):
    return SimpleNamespace(sessions_revoked_at=revoked_at, revoked_sessions=revoked)


def test_tokens_issued_before_the_cutoff_are_refused():
    cut = datetime.fromtimestamp(1_000_000, timezone.utc)
    assert access_token_revoked(_user(cut), {"iat": 999_999})
    assert not access_token_revoked(_user(cut), {"iat": 1_000_000})  # issued right after
    assert access_token_revoked(_user(cut), {})  # pre-D3 tokens carry no iat
    assert not access_token_revoked(_user(), {})


def test_only_the_revoked_family_is_refused():
    user = _user(revoked={"fam-a": 1.0})
    assert access_token_revoked(user, {"iat": 5, "fam": "fam-a"})
    assert not access_token_revoked(user, {"iat": 5, "fam": "fam-b"})
    assert not access_token_revoked(user, {"iat": 5})


def test_revocation_event_closes_matching_sockets_only():
    async def go():
        m = ConnectionManager()
        closed = []

        class Conn:
            def __init__(self, name, family, issued_at):
                self.name, self.family, self.issued_at = name, family, issued_at

            def stop(self):
                pass

            async def close_revoked(self):
                closed.append(self.name)

        conn = Conn

        a, b, c = conn("a", "f1", 100), conn("b", "f2", 100), conn("c", "f3", 300)
        m.local[7] = {a, b, c}
        m._push_local(7, {"type": sessions.EV_SESSION_REVOKED, "family": "f1"})
        await asyncio.sleep(0)
        assert closed == ["a"] and m.local[7] == {b, c}
        m._push_local(7, {"type": sessions.EV_SESSION_REVOKED, "before": 200})
        await asyncio.sleep(0)
        assert sorted(closed) == ["a", "b"] and m.local[7] == {c}
    asyncio.run(go())


@pytest.fixture
def bench(monkeypatch):
    published = []

    async def close_sockets(user_id, match):
        published.append(match)

    async def no_redis(user_id):
        return None

    monkeypatch.setattr(sessions, "_close_sockets", close_sockets)
    monkeypatch.setattr(sessions, "revoke_all_refresh_tokens", no_redis)
    return published


def _run(body):
    async def go():
        engine = create_async_engine(BENCH_URL)
        try:
            async with engine.connect() as c:
                uid = (await c.execute(text(
                    "SELECT id FROM users WHERE is_active AND NOT is_suspended ORDER BY id LIMIT 1"
                ))).scalar()
        except Exception:
            await engine.dispose()
            pytest.skip("bench Postgres not reachable")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await body(factory, uid)
        finally:
            async with engine.begin() as c:
                await c.execute(text(
                    "UPDATE users SET sessions_revoked_at = NULL, revoked_sessions = NULL WHERE id = :u"
                ), {"u": uid})
            await engine.dispose()
    asyncio.run(go())


async def _auth(factory, token):
    async with factory() as db:
        return await get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db)


def test_ending_one_session_stops_its_access_tokens_now(bench):
    async def body(factory, uid):
        mine, other = create_access_token(uid, "fam-mine"), create_access_token(uid, "fam-other")
        assert (await _auth(factory, mine)).id == uid
        async with factory() as db:
            await sessions.end_session(db, uid, "fam-mine")
        with pytest.raises(HTTPException) as e:
            await _auth(factory, mine)
        assert e.value.status_code == 401
        assert (await _auth(factory, other)).id == uid
        async with factory() as db:
            cred = HTTPAuthorizationCredentials(scheme="Bearer", credentials=mine)
            assert await get_current_user_optional(cred, db) is None
        assert bench == [{"family": "fam-mine"}]
    _run(body)


def test_sign_out_everywhere_keeps_the_token_issued_right_after(bench):
    async def body(factory, uid):
        old = create_access_token(uid, "fam-a")
        await asyncio.sleep(1.05)  # iat is whole seconds; the cutoff must land after it
        async with factory() as db:
            await sessions.end_all_sessions(db, uid)
        fresh = create_access_token(uid, "fam-b")  # change-password's own new session
        with pytest.raises(HTTPException):
            await _auth(factory, old)
        assert (await _auth(factory, fresh)).id == uid
    _run(body)


def test_concurrent_revocations_both_land_and_old_entries_are_pruned(bench):
    async def body(factory, uid):
        async with factory() as db:
            await db.execute(text(
                "UPDATE users SET revoked_sessions = jsonb_build_object('ancient', CAST(:t AS float8)) WHERE id = :u"
            ), {"t": time.time() - 7200, "u": uid})
            await db.commit()

        async def end(fam):
            async with factory() as db:
                await sessions.end_session(db, uid, fam)
        await asyncio.gather(end("f1"), end("f2"))
        async with factory() as db:
            kept = (await db.execute(text("SELECT revoked_sessions FROM users WHERE id = :u"), {"u": uid})).scalar()
        assert set(kept) == {"f1", "f2"}
    _run(body)
