import pytest
from fastapi import HTTPException

from app.services import profile_design


@pytest.fixture(autouse=True)
def cdn(monkeypatch):
    monkeypatch.setattr(profile_design.settings, "MEDIA_CDN_DOMAIN", "media.musicrant.app")


def test_accepts_a_normal_design_with_our_images():
    d = {"background": {"type": "image", "url": "https://media.musicrant.app/users/1/design/x/v1/w2048.webp"},
         "avatar": {"shape": "star", "x": 0.5, "border": {"colors": ["#ff00aa", "#00ffcc"]}}}
    assert profile_design.validate_design(d) is d


@pytest.mark.parametrize("url", [
    "https://evil.example/x.png", "http://media.musicrant.app/x.png", "javascript:alert(1)",
    "data:image/png;base64,AAAA", "//evil.example/x.png",
])
def test_refuses_foreign_or_unsafe_urls(url):
    with pytest.raises(HTTPException) as e:
        profile_design.validate_design({"background": {"url": url}})
    assert e.value.status_code == 422


def test_refuses_oversized_and_too_deep():
    with pytest.raises(HTTPException):
        profile_design.validate_design({"blob": "x" * 70_000})
    deep: dict = {}
    cur = deep
    for _ in range(12):
        cur["a"] = {}
        cur = cur["a"]
    with pytest.raises(HTTPException):
        profile_design.validate_design(deep)
