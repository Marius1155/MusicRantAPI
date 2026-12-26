"""The presign -> confirm lifecycle. Storage is faked; the ordering guarantees are the point."""
import asyncio
import io

import pytest
from fastapi import HTTPException
from PIL import Image

from app.core.config import settings
from app.integrations import s3_media
from app.services import media_uploads


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")
    monkeypatch.setattr(settings, "S3_MEDIA_BUCKET", "musicrant-media")
    monkeypatch.setattr(settings, "S3_UPLOADS_BUCKET", "musicrant-uploads")
    monkeypatch.setattr(settings, "MEDIA_MODERATION", "")


class FakeStore:
    """Records what the confirm path did, in order."""

    def __init__(self, upload: bytes | None, reported_size: int | None = None):
        self.upload = upload
        self.reported_size = reported_size
        self.calls: list[str] = []
        self.renditions: dict[tuple[str, int], list[int]] = {}
        self.originals: list[tuple[str, int, str]] = []
        self.deleted: list[str] = []
        self.verdict = None

    def install(self, monkeypatch):
        async def read_upload(key, *, max_bytes=None):
            self.calls.append("read")
            size = self.reported_size if self.reported_size is not None else len(self.upload or b"")
            if max_bytes is not None and size > max_bytes:
                raise s3_media.UploadTooLarge(f"uploaded {size} bytes, limit is {max_bytes}")
            return self.upload

        async def moderate(data):
            self.calls.append("moderate")
            return self.verdict

        async def store_renditions(prefix, version, result):
            self.calls.append("store_renditions")
            self.renditions[(prefix, version)] = [r.width for r in result.renditions]
            return s3_media.media_url(prefix, version, result.ceiling)

        async def store_original(prefix, version, data, content_type):
            self.calls.append("store_original")
            self.originals.append((prefix, version, content_type))

        async def delete_upload(key):
            self.calls.append("delete_upload")
            self.deleted.append(key)

        for name, fn in [("read_upload", read_upload), ("moderate", moderate),
                         ("store_renditions", store_renditions),
                         ("store_original", store_original), ("delete_upload", delete_upload)]:
            monkeypatch.setattr(s3_media, name, fn)
        return self


def _jpeg(w=1200, h=1200):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (40, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


def _confirm(**kw):
    base = dict(role="avatar", prefix="users/7/profile", user_id=7, token="token-0001", current_url=None)
    base.update(kw)
    return asyncio.run(media_uploads.confirm(**base))


def test_confirm_stores_renditions_and_returns_the_ceiling_url(monkeypatch):
    store = FakeStore(_jpeg()).install(monkeypatch)
    result = _confirm()

    assert result.url == "https://media.musicrant.app/users/7/profile/v1/w512.webp"
    assert result.version == 1
    assert (result.width, result.height) == (1200, 1200)
    assert store.renditions[("users/7/profile", 1)] == [128, 256, 512]
    assert len(result.colors) == 12


def test_confirm_keeps_the_original_for_user_uploads(monkeypatch):
    store = FakeStore(_jpeg()).install(monkeypatch)
    _confirm(role="avatar")
    assert store.originals == [("users/7/profile", 1, "image/jpeg")]


def test_confirm_discards_the_original_for_re_derivable_roles(monkeypatch):
    store = FakeStore(_jpeg()).install(monkeypatch)
    _confirm(role="cover", prefix="covers/rg_x")
    assert store.originals == []


def test_confirm_bumps_the_version_so_objects_stay_immutable(monkeypatch):
    store = FakeStore(_jpeg()).install(monkeypatch)
    result = _confirm(current_url="https://media.musicrant.app/users/7/profile/v4/w512.webp")
    assert result.version == 5
    assert result.url.endswith("/v5/w512.webp")


def test_missing_upload_is_a_client_error(monkeypatch):
    FakeStore(None).install(monkeypatch)
    with pytest.raises(HTTPException) as exc:
        _confirm()
    assert exc.value.status_code == 400


def test_a_non_image_upload_is_rejected_and_cleaned_up(monkeypatch):
    store = FakeStore(b"this is not an image").install(monkeypatch)
    with pytest.raises(HTTPException) as exc:
        _confirm()
    assert exc.value.status_code == 422
    assert store.deleted == ["uploads/7/token-0001"]
    assert "store_renditions" not in store.calls


def test_rejected_moderation_never_reaches_the_served_bucket(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_MODERATION", "rekognition")
    store = FakeStore(_jpeg()).install(monkeypatch)
    store.verdict = "rejected"

    with pytest.raises(HTTPException) as exc:
        _confirm()
    assert exc.value.status_code == 422
    assert store.calls == ["read", "moderate", "delete_upload"]
    assert store.renditions == {}


def test_moderation_runs_before_anything_is_stored(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_MODERATION", "rekognition")
    store = FakeStore(_jpeg()).install(monkeypatch)
    store.verdict = "approved"

    _confirm()
    assert store.calls.index("moderate") < store.calls.index("store_renditions")
    assert store.calls[-1] == "delete_upload"


def test_moderation_is_skipped_when_off(monkeypatch):
    store = FakeStore(_jpeg()).install(monkeypatch)
    _confirm()
    assert "moderate" not in store.calls


def test_presign_refuses_bad_types_and_sizes(monkeypatch):
    monkeypatch.setattr(s3_media, "configured", lambda: True)
    for content_type, size in [("application/pdf", 10), ("image/jpeg", 0),
                               ("image/jpeg", settings.MEDIA_MAX_UPLOAD_BYTES + 1)]:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(media_uploads.presign(7, content_type, size))
        assert exc.value.status_code == 422, (content_type, size)


def test_presign_is_unavailable_when_media_is_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_CDN_DOMAIN", "")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(media_uploads.presign(7, "image/jpeg", 1000))
    assert exc.value.status_code == 503


def test_an_oversized_object_is_refused_even_though_it_declared_otherwise(monkeypatch):
    """A presigned PUT does not enforce the declared size, so the real check is here."""
    store = FakeStore(_jpeg(), reported_size=settings.MEDIA_MAX_UPLOAD_BYTES + 1)
    store.install(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        _confirm()
    assert exc.value.status_code == 422
    assert store.deleted == ["uploads/7/token-0001"]
    assert store.renditions == {}


# --- derived catalog art (Cover Art Archive, Apple Music) ------------------

class FakeResponse:
    def __init__(self, status_code, content=b""):
        self.status_code = status_code
        self.content = content

    @property
    def is_success(self):
        return 200 <= self.status_code < 300


def _fake_http(monkeypatch, response=None, error=None):
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            if error is not None:
                raise error
            return response

    monkeypatch.setattr(media_uploads.httpx, "AsyncClient", lambda **kw: FakeClient())


def _ingest(**kw):
    base = dict(role="cover", prefix="covers/rg_x", source_url="https://caa/front-1200",
                current_url=None)
    base.update(kw)
    return asyncio.run(media_uploads.ingest_remote(**base))


def test_remote_cover_is_stored_without_keeping_the_original(monkeypatch):
    store = FakeStore(None).install(monkeypatch)
    _fake_http(monkeypatch, FakeResponse(200, _jpeg()))

    result = _ingest()
    assert result.url == "https://media.musicrant.app/covers/rg_x/v1/w1024.webp"
    assert store.renditions[("covers/rg_x", 1)] == [128, 256, 512, 1024]
    assert store.originals == []  # Cover Art Archive is the archive


def test_a_release_group_with_no_cover_art_is_a_miss_not_an_error(monkeypatch):
    FakeStore(None).install(monkeypatch)
    _fake_http(monkeypatch, FakeResponse(404))
    assert _ingest() is None


def test_upstream_throttling_is_retryable(monkeypatch):
    FakeStore(None).install(monkeypatch)
    for status_code in (429, 500, 503):
        _fake_http(monkeypatch, FakeResponse(status_code))
        with pytest.raises(media_uploads.RemoteFetchError):
            _ingest()


def test_network_failure_is_retryable(monkeypatch):
    import httpx

    FakeStore(None).install(monkeypatch)
    _fake_http(monkeypatch, error=httpx.ConnectError("boom"))
    with pytest.raises(media_uploads.RemoteFetchError):
        _ingest()


def test_unusable_remote_bytes_are_a_miss(monkeypatch):
    FakeStore(None).install(monkeypatch)
    _fake_http(monkeypatch, FakeResponse(200, b"not an image"))
    assert _ingest() is None


def test_a_refreshed_cover_writes_a_new_version(monkeypatch):
    FakeStore(None).install(monkeypatch)
    _fake_http(monkeypatch, FakeResponse(200, _jpeg()))
    result = _ingest(current_url="https://media.musicrant.app/covers/rg_x/v2/w1024.webp")
    assert result.version == 3


# --- same-sender dedup ----------------------------------------------------

def test_presign_skips_the_upload_when_the_sender_already_has_those_bytes(monkeypatch):
    monkeypatch.setattr(s3_media, "configured", lambda: True)

    async def already_there(prefix, version):
        return "https://media.musicrant.app/dm/u7/abc/v1/w1024.webp"

    monkeypatch.setattr(s3_media, "prefix_exists", already_there)
    ticket = asyncio.run(media_uploads.presign(7, "image/jpeg", 1000, digest="abcd" * 16))
    assert ticket.deduped is True
    assert ticket.upload_url == ""          # nothing to upload
    assert ticket.media_token.startswith("sha:")


def test_presign_still_mints_a_url_for_bytes_it_has_not_seen(monkeypatch):
    monkeypatch.setattr(s3_media, "configured", lambda: True)

    async def nothing(prefix, version):
        return None

    async def build(key, content_type, size, video=False, audio=False):
        return {"upload_url": "https://s3/put", "key": key,
                "headers": {"Content-Type": content_type}, "expires_in": 900}

    monkeypatch.setattr(s3_media, "prefix_exists", nothing)
    monkeypatch.setattr(s3_media, "build_upload_url", build)
    ticket = asyncio.run(media_uploads.presign(7, "image/jpeg", 1000, digest="abcd" * 16))
    assert ticket.deduped is False
    assert ticket.upload_url == "https://s3/put"


def test_the_dedup_namespace_is_per_sender(monkeypatch):
    """A shared namespace would let anyone test whether a file exists on the platform by
    uploading it and watching for a dedup hit."""
    a = s3_media.dm_content_prefix(7, "d" * 64)
    b = s3_media.dm_content_prefix(8, "d" * 64)
    assert a != b and a.startswith("dm/u7/") and b.startswith("dm/u8/")


def test_confirming_a_dedup_token_reuses_the_object(monkeypatch):
    store = FakeStore(None).install(monkeypatch)

    async def already_there(prefix, version):
        return "https://media.musicrant.app/dm/u7/abc/v1/w1024.webp"

    async def dims(prefix, version):
        return (1080, 1920)

    monkeypatch.setattr(s3_media, "prefix_exists", already_there)
    monkeypatch.setattr(s3_media, "stored_dimensions", dims)

    result = _confirm(role="dm", prefix="dm/u7/abc", token="sha:" + "a" * 64)
    assert result.url.endswith("/w1024.webp")
    assert (result.width, result.height) == (1080, 1920)
    assert store.calls == []   # nothing downloaded, nothing generated, nothing written
