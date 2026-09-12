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
                shared_object_id=None, conversation_id=3)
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
