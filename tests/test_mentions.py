"""resolve_mentions validation: self/dedup/cap, block, and mention_policy.

Uses a fake session + monkeypatched relationship/policy helpers (the User tsvector can't
build on SQLite), with asyncio.run, matching tests/test_subscriptions_webhook.py."""
import asyncio
from types import SimpleNamespace

from app.core.config import settings
from app.models.user import MentionPolicy
from app.services import mentions


def _user(uid, *, active=True, deleted=None, suspended=False):
    return SimpleNamespace(id=uid, is_active=active, deleted_at=deleted, is_suspended=suspended)


def _ref(uid, offset=0, length=0):
    return SimpleNamespace(user_id=uid, offset=offset, length=length)


class FakeSession:
    def __init__(self, users):
        self._users = users

    async def get(self, _model, uid):
        return self._users.get(uid)


def _run(author_id, refs, users, *, blocked=frozenset(), policies=None, followed_by_target=frozenset()):
    """followed_by_target = set of (target_id, author_id) pairs where target follows author."""
    policies = policies or {}

    async def fake_policy(db, uid):
        return policies.get(uid, MentionPolicy.EVERYONE)

    async def fake_blocked(db, a, b):
        return a in blocked or b in blocked

    async def fake_follows(db, follower, followed):
        return (follower, followed) in followed_by_target

    mentions._mention_policy = fake_policy
    mentions.is_blocked_either = fake_blocked
    mentions.follows = fake_follows

    author = _user(author_id)
    db = FakeSession(users)
    resolved = asyncio.run(mentions.resolve_mentions(db, author, refs))
    return [r.user_id for r in resolved]


def test_skips_self_and_dedups_preserving_order():
    users = {1: _user(1), 2: _user(2), 3: _user(3)}
    refs = [_ref(1), _ref(2), _ref(3), _ref(2)]  # 1 = author (self), 2 duplicated
    assert _run(1, refs, users) == [2, 3]


def test_skips_blocked_and_missing_and_inactive():
    users = {2: _user(2), 3: _user(3, active=False), 4: _user(4, suspended=True), 5: _user(5)}
    refs = [_ref(2), _ref(3), _ref(4), _ref(5), _ref(99)]  # 99 missing
    assert _run(1, refs, users, blocked={2}) == [5]


def test_policy_nobody_blocks_and_following_requires_follow():
    users = {2: _user(2), 3: _user(3), 4: _user(4)}
    refs = [_ref(2), _ref(3), _ref(4)]
    policies = {2: MentionPolicy.NOBODY, 3: MentionPolicy.FOLLOWING, 4: MentionPolicy.FOLLOWING}
    # user 3 follows the author (1); user 4 does not -> only 3 passes
    out = _run(1, refs, users, policies=policies, followed_by_target={(3, 1)})
    assert out == [3]


def test_caps_at_mention_max_per_post(monkeypatch):
    monkeypatch.setattr(settings, "MENTION_MAX_PER_POST", 3)
    users = {i: _user(i) for i in range(2, 12)}
    refs = [_ref(i) for i in range(2, 12)]
    assert _run(1, refs, users) == [2, 3, 4]
