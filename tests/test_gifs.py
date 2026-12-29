"""Saved GIFs: only GIPHY's and KLIPY's URLs are accepted, list names are trimmed, lists must be yours."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import gifs as api
from app.models.messaging import MessageType
from app.schemas.gifs import GifListRequest, SaveGifRequest
from app.schemas.messaging import SendMessageRequest
from app.schemas.review import GifRef
from app.services.messaging import message_preview
from app.utils.links import gif_kind


def test_only_provider_urls_can_be_saved():
    ok = SaveGifRequest(giphy_id="abc", url="https://media2.giphy.com/media/abc/200w.gif")
    assert ok.list_ids is None
    for bad in ["https://evil.example/x.gif", "http://media.giphy.com/x.gif", "https://giphy.com.evil.io/x.gif"]:
        with pytest.raises(ValidationError):
            SaveGifRequest(giphy_id="abc", url=bad)


def test_list_names_are_trimmed_and_not_blank():
    assert GifListRequest(name="  Reactions  ").name == "Reactions"
    with pytest.raises(ValidationError):
        GifListRequest(name="   ")


def test_a_gif_cant_be_put_in_someone_elses_list():
    class DB:
        async def get(self, _model, key):
            return SimpleNamespace(id=key, user_id=2)  # owned by user 2

    with pytest.raises(HTTPException) as e:
        asyncio.run(api._set_lists(DB(), SimpleNamespace(id=1), [7], user_id=1))
    assert e.value.status_code == 404


KLIPY = "https://static.klipy.com/ii/ab/14/af/"


def test_klipy_items_carry_an_id_that_says_what_they_are():
    ok = SaveGifRequest(giphy_id="klipy:sticker:grrr-rawr-sticker", url=KLIPY + "x.webp")
    assert gif_kind(ok.giphy_id) == "sticker"
    assert gif_kind("abc123") == gif_kind(None) == "gif"
    for bad in ["abc123", "klipy:video:x", "klipy:gif:", "klipy:gif:a/b", "klipy:gif:a b"]:
        with pytest.raises(ValidationError):
            SaveGifRequest(giphy_id=bad, url=KLIPY + "x.webp")
    with pytest.raises(ValidationError):  # a KLIPY id on a GIPHY file
        SaveGifRequest(giphy_id="klipy:gif:x", url="https://media.giphy.com/media/abc/200w.gif")


def test_a_clip_needs_a_preview_from_the_same_provider():
    clip = dict(type="GIF", gif_id="klipy:clip:love-me", gif_url=KLIPY + "x.mp4", width=1280, height=592)
    ok = SendMessageRequest(**clip, gif_still_url=KLIPY + "x.webp")
    assert ok.gif_still_url
    for still in [None, "https://evil.example/x.webp", "https://media.giphy.com/media/abc/200w.gif"]:
        with pytest.raises(ValidationError):
            SendMessageRequest(**clip, gif_still_url=still)
        with pytest.raises(ValidationError):
            GifRef(url=KLIPY + "x.mp4", width=1280, height=592, gif_id="klipy:clip:love-me", still_url=still)


def test_a_message_from_an_app_that_only_knows_giphy_still_works():
    old = SendMessageRequest(type="GIF", gif_url="https://media2.giphy.com/media/abc/200w.gif", width=200, height=100)
    assert old.gif_id is None and old.gif_still_url is None


def test_previews_name_the_kind():
    def preview(gif_id):
        return message_preview(SimpleNamespace(message_type=MessageType.GIF, view_limit=None, gif_id=gif_id))
    assert [preview(i) for i in (None, "klipy:gif:a", "klipy:sticker:a", "klipy:clip:a", "klipy:meme:a")] == [
        "GIF", "GIF", "Sticker", "Clip", "Meme"]
