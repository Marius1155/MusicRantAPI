"""Notification push-throttle decision + Option-B in-app coalescing."""
import asyncio

from app.models.social import Notification, NotificationType
from app.services.notifications import MILESTONES, record_notification, should_push

CD = 900  # cooldown seconds


# --- push throttle decision ------------------------------------------------

def test_first_activity_pushes():
    assert should_push(None, 1000.0, 1, CD) is True


def test_within_cooldown_non_milestone_silent():
    assert should_push(1000.0, 1000.0 + 60, 5, CD) is False


def test_past_cooldown_pushes():
    assert should_push(1000.0, 1000.0 + CD, 50, CD) is True


def test_milestone_pushes_within_cooldown():
    assert 100 in MILESTONES
    assert should_push(1000.0, 1000.0 + 1, 100, CD) is True


def test_non_milestone_within_cooldown_silent():
    assert should_push(1000.0, 1000.0 + 1, 101, CD) is False


# --- Option B coalescing ---------------------------------------------------

class _FakeDB:
    def __init__(self, existing=None):
        self._existing = existing
        self.added = []

    async def scalar(self, _stmt):
        return self._existing

    def add(self, obj):
        self.added.append(obj)


def _run(coro):
    return asyncio.run(coro)


def test_new_notification_created_when_none_open():
    db = _FakeDB(existing=None)
    row = _run(record_notification(db, recipient_id=1, ntype=NotificationType.LIKE,
                                   target_review_id=42, actor_id=7))
    assert db.added == [row]
    assert row.count == 1 and row.recent_actor_ids == [7] and row.is_read is False


def test_open_row_is_bumped():
    existing = Notification(recipient_id=1, type=NotificationType.LIKE, target_review_id=42,
                            count=5, recent_actor_ids=[2, 3], is_read=False)
    db = _FakeDB(existing=existing)
    row = _run(record_notification(db, 1, NotificationType.LIKE, 42, 9))
    assert row is existing
    assert row.count == 6
    assert row.recent_actor_ids == [9, 2, 3]  # newest first, capped at 3
    assert db.added == []


def test_bump_dedupes_actor_and_unreads():
    existing = Notification(recipient_id=1, type=NotificationType.LIKE, target_review_id=42,
                            count=3, recent_actor_ids=[9, 2, 3], is_read=True)
    db = _FakeDB(existing=existing)
    row = _run(record_notification(db, 1, NotificationType.LIKE, 42, 2))
    assert row.recent_actor_ids == [2, 9, 3]  # 2 moved to front, still capped at 3
    assert row.count == 4
    assert row.is_read is False  # re-surfaced


# --- in-app banner vs push --------------------------------------------------

def _run_out(monkeypatch, present: bool):
    import asyncio
    from types import SimpleNamespace

    from app.models.user import SubscriptionTier
    from app.models.social import NotificationType
    from app.workers import notification_tasks as nt
    published, pushed = [], []

    async def presence(_uid):
        return "app" if present else None

    async def publish(uid, event):
        published.append((uid, event))

    async def maybe_push(*args):
        pushed.append(args)

    class _S:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def get(self, _m, key):
            return SimpleNamespace(id=key, username="ana", display_name="Ana", profile_picture=None,
                                   subscription_tier=SubscriptionTier.PRO)

    monkeypatch.setattr(nt.realtime, "get_presence", presence)
    monkeypatch.setattr(nt.realtime, "publish", publish)
    monkeypatch.setattr(nt, "_maybe_push", maybe_push)
    monkeypatch.setattr(nt, "async_session_factory", lambda: _S())
    asyncio.run(nt._notify_out(True, 5, 9, NotificationType.LIKE, 42, 3, "Ana", "post", 60, False))
    return published, pushed


def test_someone_in_the_app_gets_the_banner_not_a_push(monkeypatch):
    published, pushed = _run_out(monkeypatch, present=True)
    assert pushed == []
    uid, event = published[0]
    assert uid == 9 and event["type"] == "notification" and event["kind"] == "like"
    # The banner describes this one like, not the coalesced "and 2 others".
    assert event["text"] == "Ana liked your post"
    assert event["target_review_id"] == 42 and event["actor"]["id"] == 5


def test_someone_away_gets_a_push(monkeypatch):
    published, pushed = _run_out(monkeypatch, present=False)
    assert published == [] and len(pushed) == 1
