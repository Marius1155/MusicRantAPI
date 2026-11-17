"""Reposts (kind detection), report type categorization, and request validation."""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.reports import DATA_TYPES, MODERATION_TYPES, REPORT_MODELS
from app.api.reviews import _kind
from app.schemas.bookmark import BookmarkRequest
from app.schemas.report import ReportCreateRequest


def _rev(**kw):
    return SimpleNamespace(repost_of_id=kw.get("repost_of_id"),
                           content_type=kw.get("content_type"),
                           parent_id=kw.get("parent_id"))


# --- repost / kind detection ----------------------------------------------

def test_kind_repost_wins():
    assert _kind(_rev(repost_of_id=5, content_type=None, parent_id=None)) == "repost"


def test_kind_review():
    assert _kind(_rev(content_type="projects")) == "review"


def test_kind_reply():
    assert _kind(_rev(parent_id=9)) == "reply"


def test_kind_post():
    assert _kind(_rev()) == "post"


# --- report categorization -------------------------------------------------

def test_report_models_cover_all_reportable():
    for ct in ("reviews", "users", "projects", "songs", "covers",
               "music_videos", "performance_videos", "events", "artists", "event_series"):
        assert ct in REPORT_MODELS


def test_moderation_vs_data_partition():
    assert MODERATION_TYPES == {"reviews", "users", "messages"}
    assert "artists" in DATA_TYPES and "event_series" in DATA_TYPES
    assert "reviews" not in DATA_TYPES and "users" not in DATA_TYPES
    # the two buckets are disjoint and together cover everything reportable
    assert MODERATION_TYPES & DATA_TYPES == set()
    assert MODERATION_TYPES | DATA_TYPES == set(REPORT_MODELS)


# --- request validation ----------------------------------------------------

def test_report_reason_required():
    with pytest.raises(ValidationError):
        ReportCreateRequest(content_type="reviews", object_id=1, reason="")


def test_report_reason_max():
    with pytest.raises(ValidationError):
        ReportCreateRequest(content_type="reviews", object_id=1, reason="x" * 1001)


def test_report_valid():
    r = ReportCreateRequest(content_type="projects", object_id=3, reason="wrong year")
    assert r.object_id == 3


def test_bookmark_request_defaults_none():
    assert BookmarkRequest().category_ids is None
    assert BookmarkRequest(category_ids=[]).category_ids == []
    assert BookmarkRequest(category_ids=[1, 2]).category_ids == [1, 2]


def test_set_password_refuses_to_replace_an_existing_password(monkeypatch):
    """Replacing a password has to go through change-password (which checks the old one)."""
    import asyncio
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from app.api.auth import set_password
    from app.schemas.auth import SetPasswordRequest

    class DB:
        async def commit(self):
            pass

    user = SimpleNamespace(hashed_password="existing-hash")
    req = SetPasswordRequest(password="NewPassw0rd!", password_confirm="NewPassw0rd!")
    with pytest.raises(HTTPException) as e:
        asyncio.run(set_password(req, user, DB()))
    assert e.value.status_code == 409 and user.hashed_password == "existing-hash"

    import app.api.auth as auth_api
    async def fake_hash(p):
        return "hashed"

    monkeypatch.setattr(auth_api, "hash_password_async", fake_hash)
    social = SimpleNamespace(hashed_password=None)
    asyncio.run(set_password(req, social, DB()))
    assert social.hashed_password == "hashed"
