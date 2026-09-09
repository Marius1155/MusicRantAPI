"""The regenerate-on-miss route: it must not be an open resize endpoint."""
import asyncio
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.integrations import s3_media
from app.services.renditions import generate
from main import app

SECRET = "a" * 64


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_FALLBACK_SECRET", SECRET)
    monkeypatch.setattr(settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")
    monkeypatch.setattr(settings, "S3_MEDIA_BUCKET", "musicrant-media")
    return TestClient(app)


@pytest.fixture
def stored(monkeypatch):
    """A cover whose ceiling rendition exists in S3, with the smaller rungs missing."""
    buf = io.BytesIO()
    Image.new("RGB", (1200, 1200), (30, 90, 160)).save(buf, "JPEG")
    ceiling = generate(buf.getvalue(), "cover").renditions[-1]
    written = {}

    async def fake_largest(prefix, version):
        return ceiling.width, ceiling.data

    async def fake_store(prefix, version, rendition):
        written[(prefix, version, rendition.width)] = rendition.data

    monkeypatch.setattr(s3_media, "largest_existing", fake_largest)
    monkeypatch.setattr(s3_media, "store_rendition", fake_store)
    return written


def test_regenerates_a_missing_rung_and_persists_it(client, stored):
    resp = client.get(
        "/internal/media/covers/rg_x/v2/w256.webp",
        headers={"x-media-fallback": SECRET},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/webp"
    assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert Image.open(io.BytesIO(resp.content)).size == (256, 256)
    assert ("covers/rg_x", 2, 256) in stored


def test_without_the_secret_it_is_forbidden(client, stored):
    assert client.get("/internal/media/covers/rg_x/v2/w256.webp").status_code == 403
    assert client.get(
        "/internal/media/covers/rg_x/v2/w256.webp", headers={"x-media-fallback": "wrong"}
    ).status_code == 403


def test_disabled_when_no_secret_is_configured(client, stored, monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_FALLBACK_SECRET", "")
    resp = client.get(
        "/internal/media/covers/rg_x/v2/w256.webp", headers={"x-media-fallback": SECRET}
    )
    assert resp.status_code == 404


def test_only_rungs_of_that_role_are_generated(client, stored):
    """384 is not on the ladder, and 2048 is above the cover cap: neither is a resize request
    we will honour."""
    for width in (384, 100, 2048):
        resp = client.get(
            f"/internal/media/covers/rg_x/v2/w{width}.webp",
            headers={"x-media-fallback": SECRET},
        )
        assert resp.status_code == 404, width
    assert stored == {}


def test_unknown_prefixes_are_refused(client, stored):
    for key in ("random/thing/v1/w256.webp", "users/7/nonsense/v1/w256.webp",
                "../../etc/passwd/v1/w256.webp"):
        resp = client.get(f"/internal/media/{key}", headers={"x-media-fallback": SECRET})
        assert resp.status_code == 404, key


def test_malformed_keys_are_refused(client, stored):
    for key in ("covers/rg_x/w256.webp", "covers/rg_x/v2/w256.jpg", "covers/rg_x/v2/big.webp"):
        resp = client.get(f"/internal/media/{key}", headers={"x-media-fallback": SECRET})
        assert resp.status_code == 404, key
