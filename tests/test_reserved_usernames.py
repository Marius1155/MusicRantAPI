"""Reserved usernames and the date of birth check, end to end through the endpoints.

Runs against the bench Postgres (`docker compose -f bench/docker-compose.yml up -d`),
skipped without it. Everything happens in one rolled-back transaction.
"""
import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.api.admin as admin_api
import app.api.auth as auth
import app.api.users as users_api
from app.models.moderation import AdminAction
from app.models.user import ReservedUsername, User, UserRole
from app.schemas.admin import ReserveUsernameRequest
from app.schemas.auth import SignupRequest, VerifyEmailRequest
from app.schemas.profile import ChangeUsernameRequest, SetBirthdateRequest
from app.services import reserved_usernames as svc
from app.utils.age import age_on

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench")
ADULT = date(1995, 5, 3)
PW = "Listening123"


def _days_old(n):
    return datetime.now(timezone.utc).date() - timedelta(days=n)


ALMOST_16, SEVENTEEN, TWELVE = _days_old(365 * 16), _days_old(365 * 17 + 30), _days_old(365 * 12 + 30)


@pytest.fixture
def run(monkeypatch):
    async def ok(*a, **k):
        return None

    async def tokens(user_id, *a, **k):
        return user_id

    async def stored(_email):
        return "hash", 0

    async def attempt(_email):
        return 1

    monkeypatch.setattr(auth, "verify_captcha", ok)
    monkeypatch.setattr(auth, "client_ip", lambda r: "1.1.1.1")
    monkeypatch.setattr(auth, "_send_code", ok)
    monkeypatch.setattr(auth, "_issue_tokens", tokens)
    monkeypatch.setattr(auth, "get_verification_code", stored)
    monkeypatch.setattr(auth, "claim_verification_attempt", attempt)
    monkeypatch.setattr(auth, "clear_verification_code", ok)
    monkeypatch.setattr(auth, "verify_verification_code", lambda *a: True)
    monkeypatch.setattr(auth.search_tasks, "enqueue_user_sync", lambda *a: None)

    def go(body):
        async def main():
            engine = create_async_engine(DB_URL)
            try:
                conn = await engine.connect()
            except Exception:
                await engine.dispose()
                pytest.skip("bench Postgres not reachable")
            outer = await conn.begin()
            db = AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
            try:
                staff = [User(email=f"zz{i}@test.co", username=f"zz_staff{i}", role=role, is_verified=True,
                              search_text="", date_of_birth=ADULT)
                         for i, role in enumerate((UserRole.SUPERUSER, UserRole.ADMIN, UserRole.ADMIN))]
                db.add_all(staff)
                await db.commit()
                await body(db, *staff)
            finally:
                await db.close()
                await outer.rollback()
                await conn.close()
                await engine.dispose()
        asyncio.run(main())
    return go


async def _refused(coro, code, text=None):
    with pytest.raises(HTTPException) as e:
        await coro
    assert e.value.status_code == code
    if text:
        assert e.value.detail == text


def _form(name, claim=None, email="zznew@test.co", born=ADULT):
    return SignupRequest(email=email, username=name, password=PW, password_confirm=PW,
                         date_of_birth=born, claim_password=claim)


async def _signup(db, *a, **k):
    await auth.signup(SimpleNamespace(), _form(*a, **k), db)
    return await db.scalar(select(User).where(User.email == k.get("email", "zznew@test.co")))


async def _reserve(db, staff, name):
    return await admin_api.reserve_username(ReserveUsernameRequest(username=name), admin=staff, db=db)


async def _list(db, staff):
    page = await admin_api.list_reserved_usernames(q="zz_", limit=100, offset=0, admin=staff, db=db)
    return {r.username: r for r in page.items}


def test_reserving_and_who_sees_the_password(run):
    async def body(db, boss, ann, ben):
        mine = await _reserve(db, ann, "@zz_Star")
        assert mine.username == "zz_Star" and len(mine.password) == 16
        assert (await _list(db, ann))["zz_Star"].password == mine.password
        assert (await _list(db, boss))["zz_Star"].password == mine.password
        other = (await _list(db, ben))["zz_Star"]
        assert other.password is None and not other.can_release and other.reserved_by_username == "zz_staff1"
        # stored encrypted, and never written to the log
        row = await svc.find(db, "ZZ_STAR")
        assert mine.password not in row.password_sealed
        logged = (await db.scalars(select(AdminAction.detail).where(AdminAction.action == "username.reserve"))).all()
        assert "@zz_Star" in logged and not any(mine.password in d for d in logged)

        await _refused(_reserve(db, ben, "ZZ_star"), 409, "That username is already reserved.")
        await _refused(_reserve(db, ben, "zz_staff0"), 409, "That username is already taken.")
        await _refused(_reserve(db, ben, "musicrant"), 403)
        await _reserve(db, boss, "musicrant")
        await _refused(admin_api.release_username(mine.id, admin=ben, db=db), 403)
        await admin_api.release_username(mine.id, admin=ann, db=db)
        assert "zz_Star" not in await _list(db, boss)
    run(body)


def test_claiming_at_signup(run):
    async def body(db, boss, ann, ben):
        r = await _reserve(db, ann, "zz_star")
        check = await auth.check_username("ZZ_Star", db)
        assert (check.available, check.reserved) == (False, True)
        free = await auth.check_username("zz_nobody_has_this", db)
        assert (free.available, free.reserved) == (True, False)
        assert not (await auth.check_username("support", db)).available

        await _refused(_signup(db, "zz_star"), 409, svc.NEEDS_PASSWORD)
        await _refused(_signup(db, "zz_star", "wrong"), 409, svc.WRONG_PASSWORD)
        await _refused(_signup(db, "support"), 409)
        user = await _signup(db, "zz_star", f" {r.password} ")
        assert user.username == "zz_star" and user.date_of_birth == ADULT
        assert (await _list(db, ann))["zz_star"].pending  # still held until the email is confirmed

        assert await auth.verify_email(VerifyEmailRequest(email="zznew@test.co", code="123456"), db) == user.id
        assert "zz_star" not in await _list(db, boss)
        assert not (await auth.check_username("zz_star", db)).reserved
        claim = await db.scalar(select(AdminAction).where(AdminAction.action == "username.claim"))
        assert claim.target_id == user.id and claim.admin_id is None
    run(body)


def test_an_unfinished_signup_gives_the_name_back(run):
    async def body(db, boss, ann, ben):
        r = await _reserve(db, ann, "zz_star")
        user = await _signup(db, "zz_star", r.password)
        # changes their mind about the name before confirming
        await _signup(db, "zz_other")
        assert not (await _list(db, ann))["zz_star"].pending
        # takes it again, then never confirms and is pruned
        await _signup(db, "zz_star", r.password)
        await db.execute(delete(User).where(User.id == user.id))
        await db.commit()
        db.expire_all()
        await db.refresh(ann)
        row = (await _list(db, ann))["zz_star"]
        assert not row.pending and row.password == r.password
    run(body)


def test_claiming_from_an_existing_account(run):
    async def body(db, boss, ann, ben):
        r = await _reserve(db, boss, "zz_star")
        change = users_api.change_username
        await _refused(change(ChangeUsernameRequest(username="zz_star"), current_user=ben, db=db), 409)
        await change(ChangeUsernameRequest(username="zz_star", claim_password=r.password), current_user=ben, db=db)
        assert ben.username == "zz_star" and await svc.find(db, "zz_star") is None
        # automatic names (Google/Apple) never land on a held one
        await _reserve(db, boss, "zz_auto")
        assert await auth._unique_username(db, "zz_auto") != "zz_auto"
        assert await auth._unique_username(db, "support") != "support"
    run(body)


def test_date_of_birth(run, monkeypatch):
    async def body(db, boss, ann, ben):
        await _refused(_signup(db, "zz_kid", born=ALMOST_16), 403, users_api.TOO_YOUNG)
        teen = await _signup(db, "zz_teen", born=SEVENTEEN)
        assert teen.limit_ads and not teen.needs_birthdate and not ann.limit_ads

        # a Google/Apple account that hasn't been asked yet
        deleted = []

        async def gone(_db, user):
            deleted.append(user.id)
        monkeypatch.setattr(users_api, "_delete_now", gone)
        ask = lambda user, born: users_api.set_birthdate(
            SetBirthdateRequest(date_of_birth=born), current_user=user, db=db)
        ben.date_of_birth = None
        assert ben.needs_birthdate and ben.limit_ads
        ben.created_at = datetime.now(timezone.utc) - timedelta(days=40)
        await _refused(ask(ben, TWELVE), 403)
        assert deleted == [] and ben.date_of_birth is None  # old account: only refused
        ben.created_at = datetime.now(timezone.utc)
        await _refused(ask(ben, TWELVE), 403)
        assert deleted == [ben.id]
        await ask(ben, ADULT)
        assert not ben.needs_birthdate
        await _refused(ask(ben, SEVENTEEN), 409)  # set once
    run(body)


def test_ages_and_impossible_dates():
    assert age_on(date(2010, 6, 15), date(2026, 6, 14)) == 15
    assert age_on(date(2010, 6, 15), date(2026, 6, 15)) == 16
    assert age_on(date(2008, 2, 29), date(2026, 2, 28)) == 17
    for bad in (date(1850, 1, 1), datetime.now(timezone.utc).date() + timedelta(days=2)):
        with pytest.raises(ValidationError):
            _form("zz_x", born=bad)


def test_passwords_are_readable_and_unique():
    seen = {svc.new_password() for _ in range(100)}
    assert len(seen) == 100 and not any(c in "0O1lI" for p in seen for c in p)
    p = seen.pop()
    assert svc.unseal(svc.seal(p)) == p and svc.unseal("garbage") is None
