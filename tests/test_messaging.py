"""Messaging unit tests: the pure helpers (channel keys, preview text, serialization
scrub). DB/Redis/WS-bound flows are left for an integration run, matching the other suites.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.core import realtime
from app.models.messaging import MessageType
from app.services.messaging import clear_for, is_muted, message_preview, visible_to
from app.services.messaging_serialize import _message_dict, _reply_preview

NOW = datetime(2026, 6, 15, tzinfo=timezone.utc)


def _msg(**kw):
    base = dict(
        id=1, conversation_id=7, sender_id=3, message_type=MessageType.TEXT, text="hi",
        media_url=None, poster_url=None, width=0, height=0, time=NOW, edited_at=None, is_deleted=False,
        replying_to_id=None, client_msg_id=None,
        shared_content_type=None, shared_object_id=None, forwarded=False, system_event=None,
        view_limit=None, duration_ms=None, gif_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# Channel keys

def test_user_channel_round_trips():
    assert realtime.user_channel(42) == "chan:user:42"
    assert realtime.user_from_channel("chan:user:42") == 42


def test_user_from_channel_rejects_other_keys():
    assert realtime.user_from_channel("presence:42") is None
    assert realtime.user_from_channel("chan:user:abc") is None


# Preview text

def test_preview_text_message():
    assert message_preview(_msg(text="hello world")) == "hello world"


def test_preview_truncates_long_text():
    assert len(message_preview(_msg(text="x" * 500))) == 140


def test_preview_for_media_types():
    assert message_preview(_msg(message_type=MessageType.IMAGE)) == "📷 Photo"
    assert message_preview(_msg(message_type=MessageType.VIDEO)) == "🎥 Video"
    assert message_preview(_msg(message_type=MessageType.GIF)) == "GIF"


def test_preview_for_share_names_the_kind():
    m = _msg(message_type=MessageType.SHARE, text=None, shared_content_type="songs", shared_object_id=4)
    assert message_preview(m) == "Shared a song"


# Serialization

def test_serialize_keeps_content_for_live_message():
    d = _message_dict(_msg(text="hi", media_url="u"), [{"user_id": 9, "emoji": "🔥"}], None, None)
    assert d["text"] == "hi" and d["media_url"] == "u"
    assert d["reactions"] == [{"user_id": 9, "emoji": "🔥"}]


def test_serialize_scrubs_deleted_message():
    d = _message_dict(_msg(text="secret", media_url="u", is_deleted=True), [], None, None)
    assert d["is_deleted"] is True
    assert d["text"] is None and d["media_url"] is None


def test_serialize_passes_through_shared_preview():
    share = {"content_type": "songs", "object_id": 4, "available": True}
    d = _message_dict(_msg(message_type=MessageType.SHARE, text=None), [], None, share)
    assert d["shared"] == share and d["type"] == "SHARE"


def test_view_limited_media_never_carries_its_url():
    m = _msg(message_type=MessageType.IMAGE, text=None, media_url="dm/u3/x.jpg", poster_url="p", view_limit=1)
    d = _message_dict(m, [], None, None, {9: 1})
    assert d["media_url"] is None and d["poster_url"] is None
    assert d["view_limit"] == 1 and d["views"] == {"9": 1}
    assert message_preview(m) == "📷 Photo · view once"


def test_views_are_counted_and_refused_once_used_up():
    import asyncio
    import pytest
    from fastapi import HTTPException
    from app.services.messaging import use_view

    class S:
        def __init__(self, row):
            self.row, self.added = row, []
        async def scalar(self, _stmt):
            return self.row
        def add(self, obj):
            self.added.append(obj)

    twice = _msg(message_type=MessageType.IMAGE, view_limit=2)
    first = S(None)
    assert asyncio.run(use_view(first, twice, 9)) == 1
    assert first.added[0].views == 1
    row = SimpleNamespace(views=1, last_viewed_at=None)
    assert asyncio.run(use_view(S(row), twice, 9)) == 0 and row.views == 2
    with pytest.raises(HTTPException) as e:
        asyncio.run(use_view(S(SimpleNamespace(views=2)), twice, 9))
    assert e.value.status_code == 410


def test_reply_preview_scrubs_deleted_parent():
    parent = _msg(id=5, text="gone", is_deleted=True)
    assert _reply_preview(parent) == {
        "id": 5, "sender_id": 3, "type": "TEXT", "text": None, "is_deleted": True, "gif_id": None,
    }
    assert _reply_preview(None) is None


def test_realtime_events_carry_iso_timestamps():
    # The app parses message times as strict ISO-8601; str(datetime) has a space instead of "T".
    import json
    from datetime import datetime, timezone
    from app.core.realtime import _json_default
    stamp = datetime(2026, 9, 27, 19, 11, 42, tzinfo=timezone.utc)
    assert json.loads(json.dumps({"time": stamp}, default=_json_default))["time"] == "2026-09-27T19:11:42+00:00"


# --- groups: invites, admins ------------------------------------------------

class _GroupSession:
    """Just enough session for add_members / ensure_an_admin / demote_admin."""

    def __init__(self, participants=(), users=(), admins_besides=0):
        self.participants = list(participants)
        self.users = {u.id: u for u in users}
        self.admins_besides = admins_besides
        self.added = []

    async def get(self, _model, key):
        return self.users.get(key)

    async def scalar(self, _stmt):
        return self.admins_besides

    async def execute(self, _stmt):
        rows = self.participants
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def test_group_members_who_dont_follow_you_are_invited_not_refused(monkeypatch):
    import asyncio
    from app.services import messaging as svc
    followers = {2}

    async def follows(_db, follower, followee):
        return follower in followers

    async def not_blocked(*_a):
        return False

    async def nobody_yet(*_a):
        return []

    async def no_existing(_stmt):
        return None

    monkeypatch.setattr(svc, "follows", follows)
    monkeypatch.setattr(svc, "is_blocked_either", not_blocked)
    monkeypatch.setattr(svc, "active_participants", nobody_yet)
    db = _GroupSession(users=[SimpleNamespace(id=i, is_active=True) for i in (2, 3)])
    db.scalar = no_existing
    added, invited = asyncio.run(svc.add_members(db, SimpleNamespace(id=1), SimpleNamespace(id=9), [2, 3]))
    assert (added, invited) == ([2], [3])
    assert {(p.user_id, p.accepted) for p in db.added} == {(2, True), (3, False)}


def test_the_longest_standing_member_takes_over_when_the_last_admin_leaves():
    import asyncio
    from app.models.messaging import ParticipantRole
    from app.services import messaging as svc
    invitee = SimpleNamespace(user_id=4, role=ParticipantRole.MEMBER, accepted=False)
    oldest = SimpleNamespace(user_id=5, role=ParticipantRole.MEMBER, accepted=True)
    newer = SimpleNamespace(user_id=6, role=ParticipantRole.MEMBER, accepted=True)
    asyncio.run(svc.ensure_an_admin(_GroupSession(participants=[invitee, oldest, newer]), 1))
    assert (invitee.role, oldest.role, newer.role) == (ParticipantRole.MEMBER, ParticipantRole.ADMIN, ParticipantRole.MEMBER)


def test_the_last_admin_cannot_be_demoted(monkeypatch):
    import asyncio
    import pytest
    from fastapi import HTTPException
    from app.models.messaging import ParticipantRole
    from app.services import messaging as svc
    me = SimpleNamespace(user_id=5, role=ParticipantRole.ADMIN)

    async def member(*_a):
        return me

    monkeypatch.setattr(svc, "require_member", member)
    with pytest.raises(HTTPException):
        asyncio.run(svc.demote_admin(_GroupSession(admins_besides=0), 1, 5))
    asyncio.run(svc.demote_admin(_GroupSession(admins_besides=1), 1, 5))
    assert me.role == ParticipantRole.MEMBER



# --- group event lines -------------------------------------------------------

def test_event_lines_read_naturally():
    from app.services.messaging import system_text
    ev = lambda action, targets=(), **kw: {"action": action, "actor_name": "Ana", "target_names": list(targets), **kw}
    assert system_text(ev("added", ["Bob"])) == "Ana added Bob"
    assert system_text(ev("added", ["Bob", "Cara"])) == "Ana added Bob and Cara"
    assert system_text(ev("invited", ["B", "C", "D", "E"])) == "Ana invited B, C and 2 others"
    assert system_text(ev("renamed", name="Pop Girlies")) == 'Ana renamed the group to "Pop Girlies"'
    assert system_text(ev("left")) == "Ana left"
    assert system_text(ev("promoted", ["Bob"])) == "Ana made Bob an admin"


def test_an_event_line_is_context_not_unread(monkeypatch):
    """It updates the inbox preview but, unlike a message, never bumps anyone's unread count."""
    import asyncio
    from app.models.messaging import MessageType
    from app.services import messaging as svc

    class S:
        def __init__(self):
            self.added, self.executed = [], []
        async def get(self, _m, key):
            return SimpleNamespace(id=key, display_name=None, username=f"u{key}")
        def add(self, obj):
            obj.id = 77
            self.added.append(obj)
        async def flush(self):
            pass
        async def execute(self, stmt):
            self.executed.append(stmt)

    db, conv = S(), SimpleNamespace(id=1)
    msg = asyncio.run(svc.add_system_message(db, conv, SimpleNamespace(id=5, display_name="Ana", username="ana"), "added", [6]))
    assert msg.message_type == MessageType.SYSTEM
    assert msg.system_event["target_names"] == ["u6"]
    assert conv.latest_message_text == "Ana added u6"
    assert db.executed == []  # no unread_count update


def test_is_muted_respects_timed_mutes():
    now = datetime.now(timezone.utc)
    assert is_muted(SimpleNamespace(muted=True, muted_until=None))
    assert is_muted(SimpleNamespace(muted=True, muted_until=now + timedelta(hours=1)))
    assert not is_muted(SimpleNamespace(muted=True, muted_until=now - timedelta(minutes=1)))
    assert not is_muted(SimpleNamespace(muted=False, muted_until=None))


def test_clear_for_hides_history_so_far():
    p = SimpleNamespace(cleared_up_to_message_id=None, removed_up_to_message_id=None, unread_count=4)
    assert str(visible_to(p)) == "true"
    clear_for(p, SimpleNamespace(latest_message_id=120))
    assert p.cleared_up_to_message_id == 120 and p.unread_count == 0
    assert "messages.id >" in str(visible_to(p))
    # an empty chat still records the clear, so it stays out of the inbox
    clear_for(p, SimpleNamespace(latest_message_id=None))
    assert p.cleared_up_to_message_id == 0


def test_voice_message_carries_its_length_and_preview():

    m = _msg(message_type=MessageType.AUDIO, text=None, media_url="https://cdn/dm/7/t/v1/voice.m4a",
             duration_ms=42_000)
    d = _message_dict(m, [], None, None)
    assert d["type"] == "AUDIO" and d["duration_ms"] == 42_000 and d["media_url"].endswith("voice.m4a")
    assert message_preview(m) == "🎤 Voice message"
