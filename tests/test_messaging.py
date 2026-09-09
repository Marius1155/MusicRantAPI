"""Messaging unit tests: the pure helpers (channel keys, preview text, serialization
scrub). DB/Redis/WS-bound flows are left for an integration run, matching the other suites.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from app.core import realtime
from app.models.messaging import MessageType
from app.services.messaging import message_preview
from app.services.messaging_serialize import _message_dict, _reply_preview

NOW = datetime(2026, 6, 15, tzinfo=timezone.utc)


def _msg(**kw):
    base = dict(
        id=1, conversation_id=7, sender_id=3, message_type=MessageType.TEXT, text="hi",
        media_url=None, poster_url=None, width=0, height=0, time=NOW, edited_at=None, is_deleted=False,
        replying_to_id=None, client_msg_id=None,
        shared_content_type=None, shared_object_id=None,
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


def test_reply_preview_scrubs_deleted_parent():
    parent = _msg(id=5, text="gone", is_deleted=True)
    assert _reply_preview(parent) == {
        "id": 5, "sender_id": 3, "type": "TEXT", "text": None, "is_deleted": True,
    }
    assert _reply_preview(None) is None
