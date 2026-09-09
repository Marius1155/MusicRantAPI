"""Tests for the review/post machinery: rating histogram math, latest-only swap on
re-review, per-category aggregates, request validation, and Cloudinary signing/webhook."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from pydantic import ValidationError

from app.integrations import cloudinary_uploads as cu
from app.models.social import SubReviewTopic
from app.schemas.review import (
    CreatePostRequest, CreateReviewRequest, GifRef, MediaUploadRequest, SubReviewItem,
)
from app.services import popularity, ratings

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


def _entity():
    ns = SimpleNamespace(star_average=0.0, reviews_count=0)
    for suf in ratings._SUFFIXES:
        setattr(ns, f"reviews_count_{suf}", 0)
    return ns


def _sql(stmt) -> str:
    return str(
        stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).replace("\n", " ")


class _Capture:
    """Stands in for AsyncSession, recording statements instead of executing them."""

    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)


def _overall(content_type, stars, delta):
    db = _Capture()
    user = SimpleNamespace(id=7)
    asyncio.run(ratings._apply_overall(db, content_type, 1, user, stars, delta))
    return [_sql(s) for s in db.stmts]


def _categories(pairs, delta):
    db = _Capture()
    asyncio.run(ratings._apply_categories(db, "projects", 1, pairs, delta))
    return [_sql(s) for s in db.stmts]


# The aggregates must move in SQL, never as a Python read-modify-write: two concurrent
# reviews of one object would otherwise both read bucket N and both write N+1, losing a
# rating and leaving star_average derived from the drifted histogram.

def test_adjust_floors_at_zero():
    obj_sql = _overall("projects", 3.0, -1)[0]
    assert "reviews_count=greatest(projects.reviews_count + -1, 0)" in obj_sql
    assert "reviews_count_3=greatest(projects.reviews_count_3 + -1, 0)" in obj_sql


def test_apply_overall_updates_object_and_user():
    stmts = _overall("projects", 4.0, +1)
    obj, usr = stmts[0], stmts[1]
    assert obj.startswith("UPDATE projects")
    assert "reviews_count=greatest(projects.reviews_count + 1, 0)" in obj
    assert "reviews_count_4=greatest(projects.reviews_count_4 + 1, 0)" in obj
    assert usr.startswith("UPDATE users")
    assert "reviews_count_4=greatest(users.reviews_count_4 + 1, 0)" in usr
    assert "project_reviews_count_4=greatest(users.project_reviews_count_4 + 1, 0)" in usr
    assert "WHERE users.id = 7" in usr


def test_average_is_derived_from_the_new_bucket_values():
    """The whole point: the recompute must see the bumped bucket, not the pre-update row."""
    obj = _overall("projects", 4.0, +1)[0]
    assert "greatest(projects.reviews_count_4 + 1, 0) * 4.0" in obj
    assert "star_average=coalesce(round(CAST(" in obj


def test_only_the_touched_bucket_moves():
    obj = _overall("projects", 4.0, +1)[0]
    # the other nine buckets appear in the average, but are never assigned
    assert "reviews_count_5=" not in obj
    assert "reviews_count_0_5=" not in obj


def test_landing_a_review_bumps_recency_but_retracting_does_not():
    assert "last_reviewed_at=now()" in _overall("projects", 4.0, +1)[0]
    assert "last_reviewed_at=" not in _overall("projects", 4.0, -1)[0]


def test_rereview_swaps_rating():
    retract = _overall("projects", 4.0, -1)[0]
    apply_ = _overall("projects", 5.0, +1)[0]
    assert "reviews_count_4=greatest(projects.reviews_count_4 + -1, 0)" in retract
    assert "reviews_count_5=greatest(projects.reviews_count_5 + 1, 0)" in apply_


def test_popularity_is_rescored_in_the_same_statement():
    obj = _overall("projects", 4.0, +1)[0]
    assert "popularity_score=CASE WHEN" in obj
    assert "log(greatest(greatest(projects.reviews_count + 1, 0)" in obj


# --- per-category aggregates -----------------------------------------------

def test_apply_category_upserts_so_concurrent_first_raters_cannot_collide():
    sql = _categories([(T.LYRICS, 4.0)], +1)[0]
    assert sql.startswith("INSERT INTO object_category_ratings")
    assert "ON CONFLICT ON CONSTRAINT uq_objcatrating DO UPDATE" in sql
    assert "count = (object_category_ratings.count + 1)" in sql


def test_apply_category_recomputes_average_from_new_values():
    sql = _categories([(T.LYRICS, 4.0)], +1)[0]
    assert "sum_stars = (object_category_ratings.sum_stars + CAST(4.0 AS NUMERIC))" in sql
    assert "star_average = round(CAST((object_category_ratings.sum_stars + CAST(4.0 AS NUMERIC)) / CAST((object_category_ratings.count + 1) AS NUMERIC)" in sql


def test_retract_category_updates_average_and_floors():
    sql = _categories([(T.LYRICS, 5.0)], -1)[0]
    assert sql.startswith("UPDATE object_category_ratings")
    assert "count=greatest(object_category_ratings.count - 1, 0)" in sql
    assert "nullif(greatest(object_category_ratings.count - 1, 0), 0)" in sql


def test_retract_missing_category_is_noop():
    """No row means nothing to take back - the WHERE simply matches nothing, and a retract
    must never insert one (that would create a negative aggregate out of thin air)."""
    sql = _categories([(T.LYRICS, 5.0)], -1)[0]
    assert not sql.startswith("INSERT")
    assert "WHERE object_category_ratings.content_type = 'projects'" in sql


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
        MediaUploadRequest(items=[{"kind": "video"}, {"kind": "image"}])


def test_media_upload_rejects_too_many():
    with pytest.raises(ValidationError):
        MediaUploadRequest(items=[{"kind": "image"}] * 5)


def test_media_upload_ok():
    req = MediaUploadRequest(items=[
        {"kind": "image", "content_type": "image/jpeg", "size": 1000},
        {"kind": "image", "content_type": "image/png", "size": 2000},
    ])
    assert [i.kind for i in req.items] == ["image", "image"]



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


# Link rows carry a mirror of the entity's popularity so genre/artist lists can rank without
# reading the entity; a rating has to move them in the same transaction.

def test_rating_propagates_popularity_to_link_rows():
    db = _Capture()
    user = SimpleNamespace(id=7)
    asyncio.run(ratings._apply_overall(db, "songs", 1, user, 4.0, +1))
    updated = {s.table.name for s in db.stmts}
    assert {"song_artists", "song_genres_ordered"} <= updated
    link = next(s for s in db.stmts if s.table.name == "song_genres_ordered")
    sql = _sql(link)
    assert "popularity_score=(SELECT songs.popularity_score" in sql
    assert "song_genres_ordered.song_id = " in sql


def test_propagation_targets_only_the_rated_object():
    db = _Capture()
    asyncio.run(popularity.sync_link_rows(db, "projects", 42))
    tables = [s.table.name for s in db.stmts]
    assert tables == ["project_artists", "project_genres_ordered"]


def test_unlinked_types_propagate_nothing():
    db = _Capture()
    asyncio.run(popularity.sync_link_rows(db, "covers", 1))
    assert db.stmts == []
