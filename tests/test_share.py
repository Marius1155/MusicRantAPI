"""Share validation (entity_exists / shareable types / review-kind) + the app-config
endpoint. Fake session + asyncio.run, matching the other suites."""
import asyncio
from types import SimpleNamespace

from app.api.app_config import app_config
from app.core.config import settings
from app.models.music import Song
from app.models.social import Review
from app.models.user import User
from app.services import share


class FakeSession:
    def __init__(self, objs):
        self.objs = objs  # {(Model, id): obj}

    async def get(self, model, oid):
        return self.objs.get((model, oid))


def _exists(content_type, object_id, objs):
    return asyncio.run(share.entity_exists(FakeSession(objs), content_type, object_id))


def test_shareable_types_cover_reviews_users_and_catalog():
    assert {"reviews", "users", "projects", "songs", "artists",
            "music_videos", "performance_videos", "events", "event_series", "covers"} == share.SHAREABLE_TYPES


def test_review_kind_classification():
    assert share._review_kind(SimpleNamespace(repost_of_id=5, content_type=None, parent_id=None)) == "repost"
    assert share._review_kind(SimpleNamespace(repost_of_id=None, content_type="songs", parent_id=None)) == "review"
    assert share._review_kind(SimpleNamespace(repost_of_id=None, content_type=None, parent_id=9)) == "reply"
    assert share._review_kind(SimpleNamespace(repost_of_id=None, content_type=None, parent_id=None)) == "post"


def test_entity_exists_unknown_type_is_false():
    assert _exists("playlists", 1, {}) is False


def test_entity_exists_review_respects_deletion():
    assert _exists("reviews", 1, {(Review, 1): SimpleNamespace(is_deleted=False)}) is True
    assert _exists("reviews", 1, {(Review, 1): SimpleNamespace(is_deleted=True)}) is False
    assert _exists("reviews", 2, {}) is False


def test_entity_exists_user_must_be_active():
    assert _exists("users", 1, {(User, 1): SimpleNamespace(is_active=True, deleted_at=None)}) is True
    assert _exists("users", 1, {(User, 1): SimpleNamespace(is_active=False, deleted_at=None)}) is False


def test_entity_exists_catalog_present_or_missing():
    assert _exists("songs", 1, {(Song, 1): SimpleNamespace()}) is True
    assert _exists("songs", 9, {}) is False


def test_app_config_reflects_settings():
    res = asyncio.run(app_config())
    assert res.ads_enabled == settings.ADS_ENABLED
    assert res.ad_interval == settings.AD_FEED_INTERVAL


def test_app_site_association_lists_every_link_path():
    from app.api.links import LINK_PATHS, apple_app_site_association_doc
    detail = apple_app_site_association_doc()["applinks"]["details"][0]
    assert detail["appIDs"] == ["8BA3H8C69Q.app.musicrant"]
    assert {c["/"] for c in detail["components"]} == {f"/{p}/*" for p in LINK_PATHS}
    assert "/posts/*" in detail["paths"] and "/event-series/*" in detail["paths"]


def test_shared_entity_builds_with_every_payload_type():
    # Pydantic resolves field types lazily, so an unimported annotation only fails on first use.
    from app.schemas.messaging import SharedEntity
    SharedEntity.model_rebuild(force=True)
    assert SharedEntity(content_type="covers", object_id=1).cover is None
