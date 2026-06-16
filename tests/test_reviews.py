"""Tests for the review/post machinery: rating histogram math, latest-only swap on
re-review, per-category aggregates, request validation, and Cloudinary signing/webhook."""
import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.integrations import cloudinary_uploads as cu
from app.models.social import SubReviewTopic
from app.schemas.review import (
    CreatePostRequest, CreateReviewRequest, GifRef, MediaUploadRequest, SubReviewItem,
)
from app.services import ratings

T = SubReviewTopic


# --- histogram helpers -----------------------------------------------------

def test_bucket_suffix_all_values():
    assert ratings.bucket_suffix(0.5) == "0_5"
    assert ratings.bucket_suffix(1.0) == "1"
    assert ratings.bucket_suffix(2.5) == "2_5"
    assert ratings.bucket_suffix(4.5) == "4_5"
    assert ratings.bucket_suffix(5.0) == "5"


def test_average_from_buckets():
    obj = _entity()
    obj.reviews_count_4 = 1
    obj.reviews_count_5 = 3
    assert ratings._average(obj, "reviews_count") == round((4 + 15) / 4, 4)


def test_adjust_floors_at_zero():
    obj = _entity()
    ratings._adjust(obj, "reviews_count", "3", -1)
    assert obj.reviews_count == 0
    assert obj.reviews_count_3 == 0


def _entity():
    ns = SimpleNamespace(star_average=0.0, reviews_count=0)
    for suf in ratings._SUFFIXES:
        setattr(ns, f"reviews_count_{suf}", 0)
    return ns


def _user():
    ns = SimpleNamespace()
    for prefix in ("reviews_count", "project_reviews_count"):
        setattr(ns, prefix, 0)
        for suf in ratings._SUFFIXES:
            setattr(ns, f"{prefix}_{suf}", 0)
    return ns


class _FakeEntityDB:
    def __init__(self, entity):
        self.entity = entity

    async def get(self, _model, _oid):
        return self.entity


def test_apply_overall_updates_object_and_user():
    entity, user = _entity(), _user()
    db = _FakeEntityDB(entity)
    asyncio.run(ratings._apply_overall(db, "projects", 1, user, 4.0, +1))
    assert entity.reviews_count == 1 and entity.reviews_count_4 == 1
    assert entity.star_average == 4.0
    assert user.reviews_count == 1 and user.reviews_count_4 == 1
    assert user.project_reviews_count == 1 and user.project_reviews_count_4 == 1


def test_rereview_swaps_rating():
    entity, user = _entity(), _user()
    db = _FakeEntityDB(entity)
    asyncio.run(ratings._apply_overall(db, "projects", 1, user, 4.0, +1))  # first review
    # re-review 4 -> 5: retract old, apply new
    asyncio.run(ratings._apply_overall(db, "projects", 1, user, 4.0, -1))
    asyncio.run(ratings._apply_overall(db, "projects", 1, user, 5.0, +1))
    assert entity.reviews_count == 1  # still one effective rating
    assert entity.reviews_count_4 == 0 and entity.reviews_count_5 == 1
    assert entity.star_average == 5.0
    assert user.project_reviews_count == 1 and user.project_reviews_count_5 == 1


# --- per-category aggregates -----------------------------------------------

class _FakeCatDB:
    def __init__(self, scalar_returns=()):
        self._ret = list(scalar_returns)
        self.added = []

    async def scalar(self, _stmt):
        return self._ret.pop(0) if self._ret else None

    def add(self, obj):
        self.added.append(obj)


def test_apply_category_creates_row():
    db = _FakeCatDB(scalar_returns=[None])
    asyncio.run(ratings._apply_categories(db, "projects", 1, [(T.LYRICS, 4.0)], +1))
    row = db.added[0]
    assert row.count == 1 and float(row.sum_stars) == 4.0 and row.star_average == 4.0


def test_retract_category_updates_average():
    existing = SimpleNamespace(count=2, sum_stars=9.0, star_average=4.5)  # was 4 and 5
    db = _FakeCatDB(scalar_returns=[existing])
    asyncio.run(ratings._apply_categories(db, "projects", 1, [(T.LYRICS, 5.0)], -1))
    assert existing.count == 1 and float(existing.sum_stars) == 4.0 and existing.star_average == 4.0


def test_retract_missing_category_is_noop():
    db = _FakeCatDB(scalar_returns=[None])
    asyncio.run(ratings._apply_categories(db, "projects", 1, [(T.LYRICS, 5.0)], -1))
    assert db.added == []


# --- request validation ----------------------------------------------------

def test_post_needs_content():
    with pytest.raises(ValidationError):
        CreatePostRequest()


def test_post_media_mutually_exclusive():
    with pytest.raises(ValidationError):
        CreatePostRequest(text="x", photos=["a"], gif=GifRef(url="u", width=1, height=1))


def test_post_ordering_and_media_exclusive():
    with pytest.raises(ValidationError):
        CreatePostRequest(text="x", photos=["a"],
                          ordering=[{"content_type": "projects", "object_id": 1}])


def test_post_valid_text_only():
    p = CreatePostRequest(text="hello")
    assert p.text == "hello"


def test_post_reply_ok():
    p = CreatePostRequest(text="hi", parent_id=5)
    assert p.parent_id == 5


def test_ordering_rejects_bad_type():
    with pytest.raises(ValidationError):
        CreatePostRequest(ordering=[{"content_type": "bananas", "object_id": 1}])


def test_ordering_allows_artists():
    p = CreatePostRequest(ordering=[
        {"content_type": "artists", "object_id": 1},
        {"content_type": "projects", "object_id": 2},
    ])
    assert len(p.ordering) == 2


def test_media_upload_rejects_mix():
    with pytest.raises(ValidationError):
        MediaUploadRequest(kinds=["video", "image"])


def test_media_upload_rejects_too_many():
    with pytest.raises(ValidationError):
        MediaUploadRequest(kinds=["image"] * 5)


def test_media_upload_ok():
    assert MediaUploadRequest(kinds=["image", "image"]).kinds == ["image", "image"]


def test_review_bad_content_type():
    with pytest.raises(ValidationError):
        CreateReviewRequest(content_type="artists", object_id=1, stars=4.0)


def test_review_song_ranking_only_projects():
    with pytest.raises(ValidationError):
        CreateReviewRequest(content_type="songs", object_id=1, stars=4.0, song_ranking=[1, 2])


def test_review_duplicate_subreview_topic():
    with pytest.raises(ValidationError):
        CreateReviewRequest(content_type="projects", object_id=1, stars=4.0, subreviews=[
            SubReviewItem(topic=T.LYRICS, stars=4.0),
            SubReviewItem(topic=T.LYRICS, stars=3.0),
        ])


def test_review_invalid_stars():
    with pytest.raises(ValidationError):
        CreateReviewRequest(content_type="projects", object_id=1, stars=3.3)


def test_review_valid():
    r = CreateReviewRequest(content_type="projects", object_id=1, stars=4.5,
                            subreviews=[SubReviewItem(topic=T.LYRICS, stars=5.0)])
    assert r.stars == 4.5 and r.subreviews[0].topic is T.LYRICS


def test_topics_by_type_disjoint_enough():
    # sanity: every reviewable type has a non-empty category set
    for ct in ratings.REVIEWABLE_TYPES:
        assert ratings.TOPICS_BY_TYPE.get(ct)


# --- Cloudinary signing / webhook ------------------------------------------

def _cloud(monkeypatch):
    monkeypatch.setattr(cu.settings, "CLOUDINARY_CLOUD_NAME", "demo")
    monkeypatch.setattr(cu.settings, "CLOUDINARY_API_KEY", "key")
    monkeypatch.setattr(cu.settings, "CLOUDINARY_API_SECRET", "secret")


def test_media_transformation():
    assert "q_auto:good" in cu._media_transformation("image")
    assert cu._media_transformation("video").startswith("c_limit")


def test_build_signed_media_upload(monkeypatch):
    _cloud(monkeypatch)
    monkeypatch.setattr(cu.settings, "IMAGE_MODERATION", "")
    params = cu.build_signed_media_upload("post_media/u1_abc", "image")
    assert params["resource_type"] == "image"
    assert params["upload_url"].endswith("/demo/image/upload")
    assert params["signature"]  # signed
    assert "transformation" in params


def test_webhook_signature_roundtrip(monkeypatch):
    _cloud(monkeypatch)
    import hashlib
    body = '{"notification_type":"moderation"}'
    ts = "1700000000"
    sig = hashlib.sha1(f"{body}{ts}secret".encode()).hexdigest()
    assert cu.verify_notification_signature(body, ts, sig) is True
    assert cu.verify_notification_signature(body, ts, "deadbeef") is False
    assert cu.verify_notification_signature(body, ts, "") is False


def test_public_id_for_post(monkeypatch):
    monkeypatch.setattr(cu.settings, "POST_UPLOAD_FOLDER", "post_media")
    assert cu.public_id_for_post(7, "tok") == "post_media/u7_tok"
