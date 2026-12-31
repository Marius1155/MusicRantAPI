"""Forwarding reuses a stored object, so deletion has to count references first."""
import asyncio
from types import SimpleNamespace

from app.models.messaging import MessageType
from app.services import messaging as svc


class FakeSession:
    """Returns a canned answer for the "is anyone else pointing at this?" lookup."""

    def __init__(self, other_reference: int | None):
        self.other_reference = other_reference

    async def scalar(self, _stmt):
        return self.other_reference

    async def get(self, *_args):
        return None


def _message(**kw):
    base = dict(id=1, public_id="dm/u7/abcdef", message_type=MessageType.IMAGE,
                is_deleted=False, text="hi", media_url="u", shared_content_type=None,
                shared_object_id=None, conversation_id=3, width=0, height=0, poster_url=None,
                view_limit=None, duration_ms=None, gif_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_the_only_reference_is_deleted_with_its_message():
    message = _message()
    to_destroy = asyncio.run(svc.delete_message(FakeSession(None), message))
    assert to_destroy == ("dm/u7/abcdef", "image")
    assert message.is_deleted is True


def test_a_forwarded_copy_keeps_the_object_alive():
    """Message 2 still shows this photo; unsending message 1 must not take it away."""
    message = _message()
    to_destroy = asyncio.run(svc.delete_message(FakeSession(other_reference=2), message))
    assert to_destroy is None
    assert message.is_deleted is True     # the row is still scrubbed


def test_a_message_with_no_media_has_nothing_to_delete():
    message = _message(public_id=None, message_type=MessageType.TEXT)
    assert asyncio.run(svc.delete_message(FakeSession(None), message)) is None


def test_a_gif_has_no_stored_object_of_ours():
    message = _message(public_id=None, message_type=MessageType.GIF)
    assert asyncio.run(svc.delete_message(FakeSession(None), message)) is None


# --- a video message is created before its URL exists ---------------------

def test_a_pending_video_is_allowed_through_with_no_url_yet():
    """start_video returns an empty URL because MediaConvert has not written the file yet;
    rejecting that stranded the transcode with no message pointing at it."""
    import inspect

    source = inspect.getsource(svc.send_message)
    assert "media_url is None" in source, "empty string must not be treated as missing media"


# --- forwarding several messages of any kind --------------------------------

class _ForwardSession:
    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}

    async def get(self, _model, mid):
        return self.messages.get(mid)

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass


def _run_forward(monkeypatch, sources, message_ids, note=None, targets=(10, 11)):
    from app.api import messaging as api
    sent = []

    async def fake_send(db, conv, user, **kw):
        msg = SimpleNamespace(id=100 + len(sent), poster_url=None, **kw)
        sent.append((conv.id, kw))
        return msg, True

    async def noop(*_a, **_k):
        return None

    async def targets_of(_db, ids, _user):
        return [SimpleNamespace(id=i) for i in ids]

    monkeypatch.setattr(api.svc, "send_message", fake_send)
    monkeypatch.setattr(api.svc, "require_member", noop)
    monkeypatch.setattr(api.svc, "require_reader", noop)
    monkeypatch.setattr(api, "dispatch_message", noop)
    monkeypatch.setattr(api, "_forward_targets", targets_of)
    asyncio.run(api._forward(_ForwardSession(sources), SimpleNamespace(id=7), message_ids, list(targets), note))
    return sent


def test_every_kind_forwards_in_original_order_to_every_target(monkeypatch):
    sources = [
        _message(id=5, message_type=MessageType.TEXT, text="hello", media_url=None, public_id=None),
        _message(id=3, message_type=MessageType.IMAGE, text=None),
        _message(id=9, message_type=MessageType.SHARE, text="my caption", media_url=None, public_id=None,
                 shared_content_type="projects", shared_object_id=42),
    ]
    sent = _run_forward(monkeypatch, sources, [9, 5, 3])
    assert [(c, kw["message_type"]) for c, kw in sent] == [
        (10, MessageType.IMAGE), (10, MessageType.TEXT), (10, MessageType.SHARE),
        (11, MessageType.IMAGE), (11, MessageType.TEXT), (11, MessageType.SHARE),
    ]
    text_kw = sent[1][1]
    assert text_kw["text"] == "hello"
    share_kw = sent[2][1]
    # The entity goes on; the original sender's caption does not.
    assert (share_kw["shared_content_type"], share_kw["shared_object_id"], share_kw["text"]) == ("projects", 42, None)
    assert sent[0][1]["public_id"] == "dm/u7/abcdef"  # same stored object, not a copy


def test_a_note_follows_the_forwarded_messages(monkeypatch):
    sent = _run_forward(monkeypatch, [_message(id=1)], [1], note=" look ", targets=(10,))
    assert [kw["message_type"] for _, kw in sent] == [MessageType.IMAGE, MessageType.TEXT]
    assert sent[-1][1]["text"] == "look"
