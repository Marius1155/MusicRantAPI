"""Saved GIFs: only Giphy's URLs are accepted, list names are trimmed, lists must be yours."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import gifs as api
from app.schemas.gifs import GifListRequest, SaveGifRequest


def test_only_giphy_urls_can_be_saved():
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
