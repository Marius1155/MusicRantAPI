"""Argon2id for new hashes; hashes made by the old passlib/bcrypt code still verify (D5)."""
import asyncio
from types import SimpleNamespace

from app.core.security import hash_password, password_needs_rehash, verify_password

# Made with passlib 1.7.4 + bcrypt 4.0.1, the exact code production ran before 2026-11.
LEGACY = "$2b$12$dhSKn4Kp70.6mQta.RjadeaC8CyfNAavJZ2WeR7H6pcU/6VF9.suq"  # "Legacy-pass-123"
LONG = "L" * 70 + "éé-tail-ignored"  # 85 bytes; passlib hashed its first 72
LEGACY_LONG = "$2b$12$dIPUJYTKAdXPKjWeKt2o/OjD/7FPRJK/BM5eoG455PRrU0zb4BMvK"


def test_new_hashes_are_argon2id_at_19mib():
    h = hash_password("Some-pass-1")
    assert h.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert verify_password("Some-pass-1", h) and not verify_password("some-pass-1", h)
    assert not password_needs_rehash(h)


def test_argon2_counts_the_whole_password():
    h = hash_password(LONG)
    assert verify_password(LONG, h)
    assert not verify_password(LONG[:72], h)


def test_old_bcrypt_hashes_still_verify_and_ask_for_a_rehash():
    assert verify_password("Legacy-pass-123", LEGACY)
    assert not verify_password("Legacy-pass-124", LEGACY)
    assert password_needs_rehash(LEGACY)


def test_old_passwords_over_72_bytes_still_verify_as_passlib_did():
    assert verify_password(LONG, LEGACY_LONG)
    assert verify_password("L" * 70 + "é" + "anything", LEGACY_LONG)  # passlib ignored the tail
    assert not verify_password("L" * 70, LEGACY_LONG)


def test_garbage_hashes_are_false_not_errors():
    assert not verify_password("x", "")
    assert not verify_password("x", "not-a-hash")
    assert not verify_password("x", "$argon2id$v=19$m=19456,t=2,p=1$broken")


def test_login_replaces_an_old_hash(monkeypatch):
    import app.api.auth as auth
    from app.core.config import settings
    from app.schemas.auth import LoginRequest

    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    async def issue(user_id, db, device=None, is_new_user=False):
        return "tokens"

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(auth, "_issue_tokens", issue)
    monkeypatch.setattr(auth, "clear_login_failures", noop)
    user = SimpleNamespace(id=1, hashed_password=LEGACY, is_active=True, is_verified=True)

    class Db:
        commits = 0

        async def execute(self, q):
            return SimpleNamespace(scalar_one_or_none=lambda: user)

        async def commit(self):
            Db.commits += 1

    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={})
    out = asyncio.run(auth.login(req, LoginRequest(identifier="m", password="Legacy-pass-123"), db=Db()))
    assert out == "tokens" and Db.commits == 1
    assert user.hashed_password.startswith("$argon2id$")
    assert verify_password("Legacy-pass-123", user.hashed_password)
