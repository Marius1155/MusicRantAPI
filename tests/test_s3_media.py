"""Unit tests for the S3 media integration: keys, URLs, validation, and the calls we make.

No AWS: the boto3 clients are replaced with fakes that record their arguments. The suite has
no async plugin, so the coroutines are driven with asyncio.run like any other sync test.
"""
import asyncio
import io

import pytest
from PIL import Image

from app.core.config import settings
from app.integrations import s3_media
from app.services.renditions import generate


@pytest.fixture(autouse=True)
def media_configured(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")
    monkeypatch.setattr(settings, "S3_MEDIA_BUCKET", "musicrant-media")
    monkeypatch.setattr(settings, "S3_UPLOADS_BUCKET", "musicrant-uploads")
    monkeypatch.setattr(settings, "AWS_REGION", "eu-central-1")


class FakeS3:
    def __init__(self):
        self.puts = []
        self.presigned = []
        self.deleted = []

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.presigned.append((op, Params, ExpiresIn))
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Signature=test"

    def put_object(self, **kw):
        self.puts.append(kw)

    def delete_object(self, **kw):
        self.deleted.append(kw)


@pytest.fixture
def fake_s3(monkeypatch):
    client = FakeS3()
    monkeypatch.setattr(s3_media, "_client", lambda: client)
    return client


def _jpeg(w, h):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (90, 140, 200)).save(buf, "JPEG")
    return buf.getvalue()


# --- keys and URLs --------------------------------------------------------

def test_key_shapes():
    assert s3_media.cover_prefix("abc-123") == "covers/rg_abc-123"
    assert s3_media.avatar_prefix(7) == "users/7/profile"
    assert s3_media.dm_prefix(4, "tok") == "dm/4/tok"
    assert s3_media.poster_prefix(s3_media.post_prefix(7, "tok")) == "posts/7/tok/poster"
    assert s3_media.rendition_key("covers/rg_x", 3, 512) == "covers/rg_x/v3/w512.webp"
    assert s3_media.original_key("users/7/profile", 2, "jpg") == "_orig/users/7/profile/v2/orig.jpg"


def test_media_url_round_trips():
    url = s3_media.media_url("covers/rg_x", 3, 1024)
    assert url == "https://media.musicrant.app/covers/rg_x/v3/w1024.webp"
    assert s3_media.parse_media_url(url) == ("covers/rg_x", 3, 1024)


def test_parse_ignores_foreign_urls():
    assert s3_media.parse_media_url(None) is None
    assert s3_media.parse_media_url("https://res.cloudinary.com/x/image/upload/v1/y.jpg") is None
    assert s3_media.parse_media_url("https://media.musicrant.app/covers/rg_x/v3/w1024.jpg") is None


def test_next_version_increments_or_starts_at_one():
    assert s3_media.next_version(None) == 1
    assert s3_media.next_version("https://res.cloudinary.com/x/a.jpg") == 1
    assert s3_media.next_version("https://media.musicrant.app/users/7/profile/v4/w512.webp") == 5


# --- upload validation ----------------------------------------------------

def test_validate_upload_accepts_what_the_clients_send():
    for content_type in ("image/jpeg", "image/png", "image/webp", "image/heic"):
        s3_media.validate_upload(content_type, 1024)
    s3_media.validate_upload("video/mp4", 1024, video=True)


def test_validate_upload_rejects_type_and_size():
    with pytest.raises(s3_media.MediaError):
        s3_media.validate_upload("application/pdf", 1024)
    with pytest.raises(s3_media.MediaError):
        s3_media.validate_upload("image/jpeg", 0)
    with pytest.raises(s3_media.MediaError):
        s3_media.validate_upload("image/jpeg", settings.MEDIA_MAX_UPLOAD_BYTES + 1)
    with pytest.raises(s3_media.MediaError):
        s3_media.validate_upload("video/mp4", 1024)  # video type without video=True


def test_build_upload_url_targets_the_quarantine_bucket(fake_s3):
    signed = asyncio.run(s3_media.build_upload_url(
        s3_media.upload_key(7, "tok"), "image/jpeg", 5000
    ))
    op, params, ttl = fake_s3.presigned[0]
    assert op == "put_object"
    assert params["Bucket"] == "musicrant-uploads"
    assert params["Key"] == "uploads/7/tok"
    assert params["ContentType"] == "image/jpeg"
    assert ttl == settings.MEDIA_UPLOAD_URL_TTL_SEC
    assert signed["headers"] == {"Content-Type": "image/jpeg"}


def test_build_upload_url_rejects_before_signing(fake_s3):
    with pytest.raises(s3_media.MediaError):
        asyncio.run(s3_media.build_upload_url("uploads/7/tok", "text/html", 10))
    assert fake_s3.presigned == []


# --- writes ---------------------------------------------------------------

def test_store_renditions_writes_immutable_webp_and_returns_the_ceiling(fake_s3):
    result = generate(_jpeg(1200, 1200), "cover")
    url = asyncio.run(s3_media.store_renditions("covers/rg_x", 2, result))

    assert url == "https://media.musicrant.app/covers/rg_x/v2/w1024.webp"
    keys = sorted(p["Key"] for p in fake_s3.puts)
    assert keys == [
        "covers/rg_x/v2/w1024.webp", "covers/rg_x/v2/w128.webp",
        "covers/rg_x/v2/w256.webp", "covers/rg_x/v2/w512.webp",
    ]
    for put in fake_s3.puts:
        assert put["Bucket"] == "musicrant-media"
        assert put["ContentType"] == "image/webp"
        assert put["CacheControl"] == "public, max-age=31536000, immutable"


def test_original_is_stored_uncached_under_its_own_prefix(fake_s3):
    asyncio.run(s3_media.store_original("users/7/profile", 1, b"rawbytes", "image/jpeg"))
    put = fake_s3.puts[0]
    assert put["Key"] == "_orig/users/7/profile/v1/orig.jpg"
    assert "CacheControl" not in put


# --- moderation -----------------------------------------------------------

def test_moderation_off_returns_none(monkeypatch, fake_s3):
    monkeypatch.setattr(settings, "MEDIA_MODERATION", "")
    assert asyncio.run(s3_media.moderate(b"bytes")) is None


def test_moderation_verdicts(monkeypatch, fake_s3):
    monkeypatch.setattr(settings, "MEDIA_MODERATION", "rekognition")

    class FakeRek:
        def __init__(self, labels):
            self.labels = labels

        def detect_moderation_labels(self, **kw):
            return {"ModerationLabels": self.labels}

    monkeypatch.setattr(s3_media, "_rek", lambda: FakeRek([]))
    assert asyncio.run(s3_media.moderate(b"bytes")) == "approved"

    monkeypatch.setattr(s3_media, "_rek", lambda: FakeRek([{"Name": "Explicit Nudity"}]))
    assert asyncio.run(s3_media.moderate(b"bytes")) == "rejected"


def test_presigned_urls_are_signed_against_the_regional_host(monkeypatch):
    """boto3's default "auto" addressing signs against the legacy global host, and S3 answers
    those with a 307 the client cannot follow: a presigned PUT is bound to its host and the
    body is not replayed. Pin virtual addressing so the URL is regional."""
    captured = {}

    def fake_boto_client(service, **kwargs):
        captured["service"] = service
        captured["config"] = kwargs.get("config")
        captured["region"] = kwargs.get("region_name")
        return FakeS3()

    monkeypatch.setattr(s3_media, "_s3", None)
    monkeypatch.setattr(s3_media.boto3, "client", fake_boto_client)

    s3_media._client()
    assert captured["service"] == "s3"
    assert captured["config"].s3["addressing_style"] == "virtual"
    assert captured["config"].signature_version == "s3v4"
